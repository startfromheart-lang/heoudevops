"""Test script to verify path conversion logic for Git Bash and WSL on Windows."""
import os
import sys

def convert_path(script_path: str, bash_executable: str) -> str:
    """
    Convert Windows path to POSIX style for bash compatibility.
    This mirrors the logic in main.py.
    """
    script_path_str = str(script_path).replace("\\", "/")
    
    if os.name == 'nt' and len(script_path_str) > 1 and script_path_str[1] == ':':
        drive = script_path_str[0].lower()
        is_wsl_bash = (
            bash_executable == 'bash' or 
            '/usr/bin/bash' in bash_executable.replace('\\', '/').lower() or 
            'system32/bash.exe' in bash_executable.replace('\\', '/').lower()
        )
        if is_wsl_bash:
            script_path_str = f'/mnt/{drive}' + script_path_str[2:]
        else:
            script_path_str = f'/{drive}' + script_path_str[2:]
    
    return script_path_str


def test_path_conversion():
    """Test path conversion for various scenarios."""
    test_cases = [
        # (windows_path, bash_executable, expected_output, description)
        (
            r"D:\taeworkspace\b-devops\deploy_java_service.sh",
            r"C:\Program Files\Git\bin\bash.exe",
            "/d/taeworkspace/b-devops/deploy_java_service.sh",
            "Git Bash path format"
        ),
        (
            r"D:\taeworkspace\b-devops\deploy_java_service.sh",
            r"C:\Windows\System32\bash.exe",
            "/mnt/d/taeworkspace/b-devops/deploy_java_service.sh",
            "WSL bash path format (System32)"
        ),
        (
            r"D:\taeworkspace\b-devops\deploy_java_service.sh",
            "bash",
            "/mnt/d/taeworkspace/b-devops/deploy_java_service.sh",
            "WSL bash (default 'bash' command)"
        ),
        (
            r"D:\taeworkspace\b-devops\deploy_java_service.sh",
            r"C:\Git\bin\bash.exe",
            "/d/taeworkspace/b-devops/deploy_java_service.sh",
            "Git Bash (custom install location)"
        ),
        (
            r"C:\Users\test\script.sh",
            r"C:\Program Files\Git\bin\bash.exe",
            "/c/Users/test/script.sh",
            "Git Bash - C drive"
        ),
        (
            r"C:\Users\test\script.sh",
            r"C:\Windows\System32\bash.exe",
            "/mnt/c/Users/test/script.sh",
            "WSL bash - C drive"
        ),
    ]
    
    print("=" * 80)
    print("Path Conversion Tests")
    print("=" * 80)
    print(f"OS: {os.name}")
    print(f"Platform: {sys.platform}")
    print("=" * 80)
    
    passed = 0
    failed = 0
    
    for windows_path, bash_executable, expected, description in test_cases:
        result = convert_path(windows_path, bash_executable)
        status = "PASS" if result == expected else "FAIL"
        
        if result == expected:
            passed += 1
        else:
            failed += 1
        
        print(f"\n[{status}] {description}")
        print(f"  Input:    {windows_path}")
        print(f"  Bash:     {bash_executable}")
        print(f"  Expected: {expected}")
        print(f"  Got:      {result}")
    
    print("\n" + "=" * 80)
    print(f"Results: {passed} passed, {failed} failed")
    print("=" * 80)
    
    return failed == 0


def test_bash_availability():
    """Test if bash is available on the system."""
    print("\n" + "=" * 80)
    print("Bash Availability Test")
    print("=" * 80)
    
    import subprocess
    
    bash_paths = [
        "bash",
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
        r"C:\Windows\System32\bash.exe",
        r"C:\Git\bin\bash.exe",
    ]
    
    available_bashes = []
    
    for bash_path in bash_paths:
        try:
            result = subprocess.run(
                [bash_path, '--version'],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                version_line = result.stdout.split('\n')[0] if result.stdout else "Unknown version"
                print(f"[AVAILABLE] {bash_path}")
                print(f"            Version: {version_line}")
                available_bashes.append(bash_path)
        except (subprocess.TimeoutExpired, FileNotFoundError, Exception) as e:
            print(f"[NOT FOUND] {bash_path}")
    
    print("\n" + "-" * 80)
    if available_bashes:
        print(f"Available bash: {available_bashes[0]}")
        print(f"Environment BASH_EXECUTABLE: {os.getenv('BASH_EXECUTABLE', 'bash')}")
    else:
        print("WARNING: No bash found on this system!")
    print("=" * 80)
    
    return available_bashes


def test_actual_script_execution():
    """Test actual script execution with the converted path."""
    print("\n" + "=" * 80)
    print("Actual Script Execution Test")
    print("=" * 80)
    
    import subprocess
    
    script_path = r"D:\taeworkspace\b-devops\deploy_java_service.sh"
    
    bash_candidates = [
        os.getenv("BASH_EXECUTABLE", "bash"),
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Windows\System32\bash.exe",
    ]
    
    for bash_exe in bash_candidates:
        converted_path = convert_path(script_path, bash_exe)
        print(f"\nTrying with: {bash_exe}")
        print(f"Converted path: {converted_path}")
        
        try:
            result = subprocess.run(
                [bash_exe, '-c', f'test -f {converted_path} && echo "File exists" || echo "File not found"'],
                capture_output=True,
                text=True,
                timeout=10
            )
            print(f"Output: {result.stdout.strip()}")
            if "File exists" in result.stdout:
                print(f"[SUCCESS] Path conversion works correctly!")
                return True
            else:
                print(f"[FAILED] File not accessible with this path format")
        except Exception as e:
            print(f"[ERROR] {e}")
    
    print("\n[FAILED] Could not find a working bash/path combination")
    return False


if __name__ == "__main__":
    print("\n" + "#" * 80)
    print("# Path Conversion Test Suite for Windows Bash Compatibility")
    print("#" * 80)
    
    test_path_conversion()
    test_bash_availability()
    
    if os.name == 'nt':
        test_actual_script_execution()
    else:
        print("\n[SKIP] Actual script execution test only runs on Windows")
    
    print("\n" + "#" * 80)
    print("# Test Suite Complete")
    print("#" * 80)
