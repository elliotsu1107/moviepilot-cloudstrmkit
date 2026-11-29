#!/usr/bin/env bash
#
# 将本地项目（唯一开发目录）镜像同步到 MoviePilot 插件仓（部署副本）。
# 本项目原本用 Windows + robocopy；本脚本为 Linux/macOS 等价实现（rsync）。
#
# 两种目标：
#   1. 本地/已挂载目录（同机目录、SMB/NFS 已挂载点）：
#        CLOUDSTRMKIT_DEPLOY_DIR=/path/to/plugins-src ./scripts/sync-to-nas.sh
#   2. SSH 远端：
#        CLOUDSTRMKIT_DEPLOY_HOST=nas.local \
#        CLOUDSTRMKIT_DEPLOY_PATH=/path/to/plugins-src \
#        [CLOUDSTRMKIT_DEPLOY_USER=user] [CLOUDSTRMKIT_DEPLOY_PORT=22] \
#        ./scripts/sync-to-nas.sh
#
# 选项：
#   -n            仅演练（dry-run），打印将要变更的文件
#   -t <目录>     覆盖目标目录（本地模式）
#   -h            显示帮助
#
# 镜像模式：--delete 会删除目标中本地已不存在的文件；排除 .git/缓存/日志。
# 脚本不硬编码任何机器路径，全部通过参数或环境变量传入。

set -euo pipefail

DRY_RUN=0
TARGET_OVERRIDE=""

usage() {
    sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'
}

while getopts ":nt:h" opt; do
    case "$opt" in
        n) DRY_RUN=1 ;;
        t) TARGET_OVERRIDE="$OPTARG" ;;
        h) usage; exit 0 ;;
        *) usage; exit 2 ;;
    esac
done

SOURCE="${CLOUDSTRMKIT_SOURCE:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
LOCAL_DIR="${TARGET_OVERRIDE:-${CLOUDSTRMKIT_DEPLOY_DIR:-}}"
REMOTE_HOST="${CLOUDSTRMKIT_DEPLOY_HOST:-}"
REMOTE_PATH="${CLOUDSTRMKIT_DEPLOY_PATH:-}"
REMOTE_USER="${CLOUDSTRMKIT_DEPLOY_USER:-}"
REMOTE_PORT="${CLOUDSTRMKIT_DEPLOY_PORT:-22}"

die() { echo "[失败] $*" >&2; exit 1; }
log() { echo "[同步] $*"; }

# --- 源目录校验 ---
[[ -f "$SOURCE/package.v3.json" ]] || die "源目录缺少 package.v3.json：$SOURCE"
[[ -f "$SOURCE/plugins.v3/cloudstrmkit/__init__.py" ]] || die "源目录缺少插件入口：$SOURCE"

# --- 目标解析 ---
MODE=""
if [[ -n "$LOCAL_DIR" ]]; then
    MODE="local"
    DEST="$LOCAL_DIR"
elif [[ -n "$REMOTE_HOST" && -n "$REMOTE_PATH" ]]; then
    MODE="ssh"
    if [[ -n "$REMOTE_USER" ]]; then
        DEST="$REMOTE_USER@$REMOTE_HOST:$REMOTE_PATH"
    else
        DEST="$REMOTE_HOST:$REMOTE_PATH"
    fi
else
    die "未指定目标：设置 CLOUDSTRMKIT_DEPLOY_DIR，或 CLOUDSTRMKIT_DEPLOY_HOST + CLOUDSTRMKIT_DEPLOY_PATH"
fi

# --- 目标安全检查（防止误镜像到错误目录） ---
if [[ "$MODE" == "local" ]]; then
    [[ -d "$DEST" ]] || die "目标目录不存在：$DEST（请先创建或确认挂载）"
    SRC_REAL="$(cd "$SOURCE" && pwd -P)"
    DEST_REAL="$(cd "$DEST" && pwd -P)"
    [[ "$SRC_REAL" != "$DEST_REAL" ]] || die "目标与源相同：$DEST"
    case "$SRC_REAL/" in
        "$DEST_REAL"/*) die "目标不能是源的父目录：$DEST" ;;
    esac
    if [[ -n "$(ls -A "$DEST" 2>/dev/null)" && ! -f "$DEST/package.v3.json" && "${CLOUDSTRMKIT_FORCE:-0}" != "1" ]]; then
        die "目标非空且不像插件仓（缺 package.v3.json）：$DEST；确认无误可设 CLOUDSTRMKIT_FORCE=1"
    fi
else
    SSH_OPTS=(-p "$REMOTE_PORT" -o ConnectTimeout=10)
    ssh "${SSH_OPTS[@]}" "$REMOTE_HOST" "test -d '$REMOTE_PATH'" \
        || die "远端目录不存在：$REMOTE_HOST:$REMOTE_PATH（检查地址/端口/账号）"
fi

# --- rsync 参数 ---
# 用 -rlt 而非 -a：只同步内容/目录结构与时间，保留远端已有的权限与属主
# （NAS 插件仓常见 700 权限与 root 属组，强行改成本地值既无必要还可能报错）。
RSYNC_ARGS=(
    -rlt
    --checksum
    --delete
    --human-readable
    --itemize-changes
    --exclude=.git/
    --exclude=__pycache__/
    --exclude='*.py[cod]'
    --exclude='*.pyo'
    --exclude=.idea/
    --exclude=.vscode/
    --exclude='*.log'
    --exclude=.DS_Store
    --exclude=Thumbs.db
    --exclude=tmp/
)
[[ "$DRY_RUN" == "1" ]] && RSYNC_ARGS+=(-n)

if [[ "$MODE" == "ssh" ]]; then
    RSYNC_ARGS+=(-e "ssh -p $REMOTE_PORT -o ConnectTimeout=10")
fi

log "源：$SOURCE"
log "目标：$DEST（$MODE 模式）"
[[ "$DRY_RUN" == "1" ]] && log "演练模式：不写入任何文件"

rsync "${RSYNC_ARGS[@]}" "$SOURCE/" "$DEST/"

# --- 同步后校验版本一致 ---
LOCAL_VERSION="$(grep -m1 '"version"' "$SOURCE/package.v3.json" | sed 's/.*"version": *"\([^"]*\)".*/\1/')"
if [[ "$MODE" == "local" && "$DRY_RUN" != "1" ]]; then
    cmp -s "$SOURCE/package.v3.json" "$DEST/package.v3.json" \
        || die "同步后校验失败：package.v3.json 不一致"
    log "校验通过：package.v3.json 一致（版本 $LOCAL_VERSION）"
elif [[ "$MODE" == "ssh" && "$DRY_RUN" != "1" ]]; then
    REMOTE_SUM="$(ssh -p "$REMOTE_PORT" -o ConnectTimeout=10 "$REMOTE_HOST" \
        "sha256sum '$REMOTE_PATH/package.v3.json'" 2>/dev/null | awk '{print $1}' || true)"
    LOCAL_SUM="$(sha256sum "$SOURCE/package.v3.json" | awk '{print $1}')"
    if [[ -n "$REMOTE_SUM" && "$REMOTE_SUM" == "$LOCAL_SUM" ]]; then
        log "校验通过：远端 package.v3.json 一致（版本 $LOCAL_VERSION）"
    else
        log "警告：远端校验未完成（可能提示登录），请手动确认"
    fi
fi

log "完成：版本 $LOCAL_VERSION。若源码有变更，请在 MoviePilot 强制安装后核对 /ping 版本。"
