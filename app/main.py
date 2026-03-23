"""Secure webhook listener that triggers deployment scripts for Node and Java services."""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Dict

from asyncio.subprocess import create_subprocess_exec

from fastapi import FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse

LOGGER = logging.getLogger("webhook_listener")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

BASE_DIR = Path(__file__).resolve().parent.parent
BASH_EXECUTABLE = os.getenv("BASH_EXECUTABLE", "bash")
MAX_OUTPUT_CHARS = 4000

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

# 跟踪正在运行的部署进程
_RUNNING_PROCESSES: Dict[str, asyncio.subprocess.Process] = {}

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
    # Convert to WSL path only if using WSL bash
    if os.name == 'nt' and script_path_str[1] == ':':
        # Check if using WSL bash (contains 'wsl' in the path or BASH_EXECUTABLE)
        bash_exe = BASH_EXECUTABLE.lower()
        is_wsl = 'wsl' in bash_exe or 'wsl.exe' in bash_exe
        if is_wsl:
            drive = script_path_str[0].lower()
            script_path_str = f'/mnt/{drive}' + script_path_str[2:]
        # Otherwise keep the Windows POSIX-style path (e.g., D:/... or /d/...) for Git Bash/Cygwin
    process = await create_subprocess_exec(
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
