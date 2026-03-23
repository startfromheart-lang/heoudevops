#!/usr/bin/env bash
set -euo pipefail

# --- Configuration ---------------------------------------------------------
CODE_FLAG="${1:-}"
BIZ="${2:-}"
REPO_URL="git@gitee.com:aihoome/$BIZ.git"
REPO_DIR="$BIZ"
BRANCH="master"
MVN_CMD="${MVN_CMD:-mvn}"
JAR_PATH="$CODE_FLAG/target/$CODE_FLAG.jar"
JAVA_CMD="${JAVA_CMD:-java}"
JAVA_OPTS="${JAVA_OPTS:--Xms1024m -Xmx1024m}"
APP_IDENTIFIER="${APP_IDENTIFIER:-$CODE_FLAG.jar}"  # Used to detect/rerun the process
START_LOG="$CODE_FLAG-deployment.log"
# ---------------------------------------------------------------------------

# --- 添加日志重定向 ---
LOG_FILE="$CODE_FLAG-deploy-script.log"  # 日志文件路径
exec > >(tee -a "$LOG_FILE") 2>&1  # 标准输出和标准错误都重定向到文件（同时保留终端显示

export SOURCE_DATE_EPOCH=$(date +%s)

# Remove old code to ensure a clean workspace
if [ -d "$REPO_DIR" ]; then
  echo "Removing existing directory $REPO_DIR ..."
  rm -rf "$REPO_DIR"
fi

# Clone or update repository
if [ -d "$REPO_DIR/.git" ]; then
  echo "Updating existing repository in $REPO_DIR ..."
  git -C "$REPO_DIR" fetch --all
  git -C "$REPO_DIR" checkout "$BRANCH"
  git -C "$REPO_DIR" pull --ff-only origin "$BRANCH"
else
  echo "Cloning repository from $REPO_URL into $REPO_DIR ..."
  git clone --branch "$BRANCH" "$REPO_URL" "$REPO_DIR"
fi

cd "$REPO_DIR"

# Build the project with Maven
echo "Building project via $MVN_CMD ..."
$MVN_CMD clean package -DskipTests

if [ ! -f "$JAR_PATH" ]; then
  echo "Error: Built artifact $(pwd)/$JAR_PATH was not found" >&2
  exit 1
fi

ABS_JAR_PATH="$(pwd)/$JAR_PATH"

echo "Build succeeded. Preparing to restart service ..."

# Kill existing Java process only after a successful build
if pgrep -f "$APP_IDENTIFIER" >/dev/null; then
  echo "Stopping existing $APP_IDENTIFIER process ..."
  mapfile -t RUNNING_PIDS < <(pgrep -f "$APP_IDENTIFIER")
  for PID in "${RUNNING_PIDS[@]}"; do
    echo "Killing PID $PID"
    kill "$PID"
  done
  # Wait for processes to exit cleanly
  for PID in "${RUNNING_PIDS[@]}"; do
    wait "$PID" 2>/dev/null || true
  done
else
  echo "No running process found for $APP_IDENTIFIER"
fi

# Copy JAR to script directory
SCRIPT_DIR="$(dirname "$0")"
echo "Copying JAR to script directory: $SCRIPT_DIR ..."
cp "$ABS_JAR_PATH" "$SCRIPT_DIR/"

# Start the new Java process in the background
APP_HOME="$SCRIPT_DIR"
cd "$APP_HOME"

echo "Starting new $APP_IDENTIFIER process ..."
nohup "$JAVA_CMD" $JAVA_OPTS -jar "$CODE_FLAG.jar" >"$START_LOG" 2>&1 &
NEW_PID=$!

echo "Deployment complete. New PID: $NEW_PID"
