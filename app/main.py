"""Secure webhook listener that triggers deployment scripts for Node and Java services."""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Dict, Optional, Union

# Set ProactorEventLoop for Windows to support subprocess operations
# This must be done EARLY - before any event loop is created
if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

from asyncio.subprocess import create_subprocess_exec


class _ThreadSubprocess:
    """
    A wrapper for subprocess.Popen that runs in a separate thread and provides
    an asyncio-like interface. This avoids issues with incompatible event loops
    on Windows where SelectorEventLoop doesn't support subprocess operations.
    """
    def __init__(self, process: subprocess.Popen):
        self._process = process
        self._wait_thread: Optional[threading.Thread] = None
        self._returncode: Optional[int] = None

    @property
    def returncode(self) -> Optional[int]:
        if self._returncode is None:
            self._returncode = self._process.poll()
        return self._returncode

    def terminate(self) -> None:
        """Terminate the process."""
        try:
            self._process.terminate()
        except Exception:
            pass

    def kill(self) -> None:
        """Kill the process."""
        try:
            self._process.kill()
        except Exception:
            pass

    async def wait(self) -> int:
        """Wait for the process to complete asynchronously."""
        if self._returncode is not None:
            return self._returncode

        loop = asyncio.get_running_loop()
        self._returncode = await loop.run_in_executor(None, self._process.wait)
        return self._returncode


def _run_subprocess_sync(*args, **kwargs) -> subprocess.Popen:
    """Run a subprocess synchronously (called in a thread)."""
    # Remove any asyncio-specific kwargs
    kwargs.pop('loop', None)
    kwargs.pop('stdout', None)
    kwargs.pop('stderr', None)
    kwargs.pop('stdin', None)
    
    return subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        cwd=kwargs.get('cwd'),
        env=kwargs.get('env'),
        shell=False,
        text=False,
    )


# Wrapper for create_subprocess_exec to ensure event loop is correct
async def _safe_create_subprocess_exec(*args, **kwargs) -> _ThreadSubprocess:
    """
    A safe wrapper for creating subprocesses that works on Windows
    regardless of the event loop type being used.
    """
    # On Windows, always use the thread-based approach to avoid event loop issues
    if sys.platform == 'win32':
        try:
            loop = asyncio.get_running_loop()
            # Pass kwargs via closure/partial to avoid issues with run_in_executor
            def run_subprocess():
                return _run_subprocess_sync(*args, **kwargs)
            process = await loop.run_in_executor(None, run_subprocess)
            return _ThreadSubprocess(process)
        except Exception as e:
            LOGGER.error("Failed to create subprocess via thread: %s", e)
            raise
    
    # On non-Windows platforms, use the standard asyncio subprocess
    return await create_subprocess_exec(*args, **kwargs)

from fastapi import FastAPI, Header, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

LOGGER = logging.getLogger("webhook_listener")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BASE_DIR / "app" / "templates"
BASH_EXECUTABLE = os.getenv("BASH_EXECUTABLE", "bash")
MAX_OUTPUT_CHARS = 4000


# Check bash availability on Windows
def _check_bash_availability() -> bool:
    """Check if bash is available and working on the system."""
    if sys.platform != 'win32':
        return True
    try:
        import subprocess
        result = subprocess.run(
            [BASH_EXECUTABLE, '--version'],
            capture_output=True,
            text=True,
            timeout=5
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, FileNotFoundError, Exception):
        return False


BASH_AVAILABLE = _check_bash_availability()

# 映射 code_flag 到脚本和日志
SCRIPT_MAPPING = {
    "aihoo-patient-api": {
        "biz": "aihoo-biz-service",
        "script": BASE_DIR / "deploy_java_service.sh",
        "log": BASE_DIR / "aihoo-patient-api-deploy.log",
    },
    "aihoo-doctor-api": {
        "biz": "aihoo-biz-service",
        "script": BASE_DIR / "deploy_java_service.sh",
        "log": BASE_DIR / "aihoo-doctor-api-deploy.log",
    },
    "aihoo-admin": {
        "biz": "aihoo-biz-service",
        "script": BASE_DIR / "deploy_java_service.sh",
        "log": BASE_DIR / "aihoo-admin-deploy.log",
    }
}

app = FastAPI(title="Secure Webhook Deployment Service", version="1.0.0")


def _ensure_proactor_event_loop() -> None:
    """Ensure that the ProactorEventLoop is being used on Windows platforms.
    
    This is necessary because the default SelectorEventLoop on Windows
    does not support subprocess operations, which are critical for deployment.
    """
    if sys.platform != 'win32':
        return
        
    try:
        # Check if we're already using ProactorEventLoop
        policy = asyncio.get_event_loop_policy()
        if isinstance(policy, asyncio.WindowsProactorEventLoopPolicy):
            return
            
        # If not, set the correct policy
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        LOGGER.info("Successfully set WindowsProactorEventLoopPolicy")
    except Exception as e:
        LOGGER.warning("Failed to set ProactorEventLoopPolicy: %s", e)


@app.on_event("startup")
async def _verify_event_loop_on_startup() -> None:
    """Verify and ensure correct event loop configuration on application startup."""
    if sys.platform == 'win32':
        _ensure_proactor_event_loop()
        # Log the current event loop type for debugging
        loop = asyncio.get_event_loop_policy().get_event_loop()
        LOGGER.info(
            "Windows platform detected: Using event loop type: %s",
            type(loop).__name__
        )


# 初始化模板
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# 跟踪正在运行的部署进程
_RUNNING_PROCESSES: Dict[str, Union[asyncio.subprocess.Process, _ThreadSubprocess]] = {}

# 从环境变量加载允许触发部署的分支/标签集合
def _allowed_refs() -> set[str]:
    env_value = os.getenv("ALLOWED_REFS", "")
    refs = {item.strip() for item in env_value.split(",") if item.strip()}
    return refs


REQUIRED_GITEE_TOKEN = "githook@090909"


# 校验 Gitee Token，确保请求来自可信来源
def _authenticate_request(gitee_token: str | None) -> None:
    if gitee_token != REQUIRED_GITEE_TOKEN:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid X-Gitee-Token header.")


# 启动实际的部署脚本
async def _run_deploy_script(script_path: Path, log_path: Path, code_flag: str, biz: str) -> int:
    # Check bash availability first
    if not BASH_AVAILABLE:
        error_msg = (
            f"Bash executable '{BASH_EXECUTABLE}' is not available on this system. "
            f"On Windows, please install WSL (Windows Subsystem for Linux) or Git Bash, "
            f"or set BASH_EXECUTABLE environment variable to the correct bash path."
        )
        LOGGER.error(error_msg)
        raise RuntimeError(error_msg)

    # 检查并终止同一 code_flag 的旧进程
    if code_flag in _RUNNING_PROCESSES:
        old_process = _RUNNING_PROCESSES[code_flag]
        if old_process.returncode is None:
            LOGGER.warning("Terminating existing deployment process for %s", code_flag)
            old_process.terminate()
            try:
                await asyncio.wait_for(old_process.wait(), timeout=10)
            except asyncio.TimeoutError:
                LOGGER.error("Process for %s did not terminate gracefully; killing", code_flag)
                old_process.kill()
                await old_process.wait()
            except Exception as e:
                LOGGER.error("Error terminating old process for %s: %s", code_flag, e)

    # Convert Windows path to POSIX style for bash compatibility
    script_path_str = str(script_path).replace("\\", "/")
    # Convert to Git Bash/WSL path format on Windows
    if os.name == 'nt' and script_path_str[1] == ':':
        drive = script_path_str[0].lower()
        # Use Git Bash format /c/... which works with both Git Bash and WSL
        script_path_str = f'/{drive}' + script_path_str[2:]
    process = await _safe_create_subprocess_exec(
        BASH_EXECUTABLE,
        script_path_str,
        code_flag,
        biz,
        cwd=str(BASE_DIR),
        env=os.environ.copy(),
    )

    # 记录新进程
    _RUNNING_PROCESSES[code_flag] = process

    returncode = -1
    try:
        returncode = await process.wait()
        return returncode
    except asyncio.CancelledError:
        LOGGER.warning("Deployment script %s cancelled; terminating process", script_path)
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=10)
            except asyncio.TimeoutError:
                LOGGER.error("Process %s did not terminate gracefully; killing", script_path)
                process.kill()
                await process.wait()
        raise
    finally:
        # 清理进程记录
        _RUNNING_PROCESSES.pop(code_flag, None)


# 顶层部署流程
async def _deploy_job(script_path: Path, log_path: Path, code_flag: str, biz: str) -> None:
    LOGGER.info("Starting deployment via %s", script_path)

    try:
        returncode = await _run_deploy_script(script_path, log_path, code_flag, biz)
        level = logging.INFO if returncode == 0 else logging.ERROR
        LOGGER.log(level, "Deployment completed (code=%s)", returncode)
    except asyncio.CancelledError:
        LOGGER.warning("Deployment task for %s was cancelled", script_path)
        raise


# 异步调度部署任务
def _schedule_deploy(script_path: Path, log_path: Path, code_flag: str, biz: str) -> None:
    loop = asyncio.get_running_loop()
    loop.create_task(_deploy_job(script_path, log_path, code_flag, biz))


# 统一处理 webhook 请求：校验、过滤、调度
async def _process_hook(
    request: Request,
    x_gitee_token: str | None,
    script_path: Path,
    log_path: Path,
    code_flag: str,
    biz: str,
    force: bool = False,
) -> JSONResponse:
    body = await request.body()
    _authenticate_request(x_gitee_token)

    if not body:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Request body is required.")

    try:
        payload = await request.json()
    except Exception as exc:  # invalid json
        LOGGER.warning("Invalid JSON payload: %s", exc)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload.")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Payload must be a JSON object.")

    refs = _allowed_refs()
    payload_ref = payload.get("ref")
    if refs and payload_ref not in refs:
        LOGGER.info("Ignoring webhook for ref '%s' (allowed: %s)", payload_ref, ", ".join(sorted(refs)))
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={"status": "ignored", "reason": "ref not allowed"},
        )

    # 检查 commits 中是否有 modified 条目以 code_flag 开头
    # 如果 force 为 True，则跳过检查
    if not force:
        commits = payload.get("commits", [])
        has_relevant_changes = False
        for commit in commits:
            modified = commit.get("modified", [])
            for file_path in modified:
                if file_path.startswith(code_flag):
                    has_relevant_changes = True
                    break
            if has_relevant_changes:
                break

        if not has_relevant_changes:
            LOGGER.info("Ignoring webhook: no changes in '%s' related files", code_flag)
            return JSONResponse(
                status_code=status.HTTP_202_ACCEPTED,
                content={"status": "ignored", "reason": "no relevant changes"},
            )
    else:
        LOGGER.info("Force deployment enabled, skipping change detection for '%s'", code_flag)

    _schedule_deploy(script_path, log_path, code_flag, biz)

    return JSONResponse(status_code=status.HTTP_200_OK, content={"status": "accepted"})


@app.get("/", response_class=HTMLResponse, summary="项目介绍")
async def index(request: Request) -> HTMLResponse:
    """返回项目介绍和使用说明"""
    return templates.TemplateResponse("index.html", {"request": request})


@app.post("/do", summary="Handle deployment by code_flag")
async def handle_deploy(
    request: Request,
    code_flag: str,
    force: bool = False,
    x_gitee_token: str | None = Header(default=None, alias="X-Gitee-Token"),
) -> JSONResponse:
    if code_flag not in SCRIPT_MAPPING:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid code_flag")
    mapping = SCRIPT_MAPPING[code_flag]
    script_path = mapping["script"]
    log_path = mapping["log"]
    biz = mapping["biz"]
    return await _process_hook(request, x_gitee_token, script_path, log_path, code_flag, biz, force)
