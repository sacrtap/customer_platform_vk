#!/bin/bash
# 客户运营中台 - Docker Compose 生产环境部署脚本

set -e

echo "🚀 开始部署客户运营中台..."

# 配置变量
COMPOSE_FILE="deploy/docker-compose.yml"
VERSION=${1:-latest}

# 基础镜像（由 CI 同步到 GHCR，避免部署时依赖 Docker Hub）
REGISTRY_OWNER="${GITHUB_REPOSITORY:-sacrtap/customer_platform_vk}"
POSTGRES_IMAGE="${POSTGRES_IMAGE:-ghcr.io/${REGISTRY_OWNER}-base-postgres:18-alpine}"
REDIS_IMAGE="${REDIS_IMAGE:-ghcr.io/${REGISTRY_OWNER}-base-redis:7-alpine}"
export POSTGRES_IMAGE REDIS_IMAGE

# 颜色定义
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

log_info() {
    echo -e "${GREEN}[INFO]${NC} $1"
}

log_warn() {
    echo -e "${YELLOW}[WARN]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

log_step() {
    echo -e "${BLUE}[STEP]${NC} $1"
}

# 检查依赖
CONTAINER_RUNTIME=""

check_dependencies() {
    log_info "检查依赖..."

    # 非交互式 shell（如 SSH 远程执行）PATH 可能不完整
    # 扩展 PATH 包含容器运行时常见安装路径（含 Homebrew Apple Silicon 路径和自定义 podman 路径）
    export PATH="$PATH:/usr/bin:/usr/local/bin:/usr/libexec:/usr/libexec/podman:/opt/homebrew/bin:/opt/homebrew/sbin:/opt/podman/bin"

    # 检测容器运行时：不仅检查命令存在，还要验证 daemon 可用
    detect_runtime() {
        local runtime=$1
        local cmd_path

        # 查找命令路径
        cmd_path=$(command -v "$runtime" 2>/dev/null) || return 1

        # 验证 daemon 是否可用
        if [ "$runtime" = "podman" ]; then
            # Podman 无 daemon 模式，只需验证命令可执行
            if [ -x "$cmd_path" ]; then
                CONTAINER_RUNTIME="podman"
                return 0
            fi
        elif [ "$runtime" = "docker" ]; then
            # Docker 需要 daemon 运行
            if docker info &>/dev/null; then
                CONTAINER_RUNTIME="docker"
                return 0
            fi
        fi
        return 1
    }

    # Podman 优先
    if detect_runtime podman; then
        log_info "检测到 Podman"

        # 配置 Podman 使用文件式认证（避免 macOS keychain 问题）
        if [ "$(uname)" = "Darwin" ]; then
            export REGISTRY_AUTH_FILE="${HOME}/.config/containers/auth.json"
            mkdir -p "$(dirname "$REGISTRY_AUTH_FILE")"
            if [ ! -f "$REGISTRY_AUTH_FILE" ]; then
                echo '{"auths":{}}' > "$REGISTRY_AUTH_FILE"
            fi
            log_info "已配置 Podman 使用文件式认证"

            # 为 docker-compose 创建无 credsStore 的配置文件，避免 macOS Keychain 在 SSH 非交互式会话中不可用
            export DOCKER_CONFIG="${HOME}/.config/containers/docker"
            mkdir -p "$DOCKER_CONFIG"
            if [ -f "${HOME}/.docker/config.json" ]; then
                python3 -c "
import json
with open('${HOME}/.docker/config.json') as f:
    c = json.load(f)
c.pop('credsStore', None)
c.pop('credHelpers', None)
with open('${DOCKER_CONFIG}/config.json', 'w') as f:
    json.dump(c, f)
" 2>/dev/null || echo '{"auths":{}}' > "${DOCKER_CONFIG}/config.json"
            else
                echo '{"auths":{}}' > "${DOCKER_CONFIG}/config.json"
            fi
            log_info "已配置 docker-compose 使用文件式认证（绕过 Keychain）"
        fi
    elif detect_runtime docker; then
        log_info "检测到 Docker"
    else
        log_error "Podman 或 Docker 未安装或 daemon 未运行，请先安装并启动"
        exit 1
    fi

    # 检查 compose 命令
    if [ "$CONTAINER_RUNTIME" = "podman" ]; then
        # Podman 优先使用 podman compose 或 podman-compose
        if podman compose version &>/dev/null; then
            COMPOSE_CMD="podman compose"
        elif command -v podman-compose &> /dev/null; then
            COMPOSE_CMD="podman-compose"
        else
            log_error "podman compose 或 podman-compose 未安装"
            log_error "请安装: dnf install podman-compose 或 pip install podman-compose"
            exit 1
        fi
    elif [ "$CONTAINER_RUNTIME" = "docker" ]; then
        # Docker 使用 docker-compose 或 docker compose
        if command -v docker-compose &> /dev/null; then
            COMPOSE_CMD="docker-compose"
        elif docker compose version &>/dev/null; then
            COMPOSE_CMD="docker compose"
        else
            log_error "docker-compose 未安装"
            exit 1
        fi
    fi

    log_info "使用 compose 命令：$COMPOSE_CMD"
    log_info "依赖检查通过"
}

# 检查配置文件
check_config() {
    log_info "检查配置文件..."

    if [ ! -f "$COMPOSE_FILE" ]; then
        log_error "未找到 $COMPOSE_FILE"
        exit 1
    fi

    if [ ! -f "deploy/docker/Containerfile" ]; then
        log_error "未找到 deploy/docker/Containerfile"
        exit 1
    fi

    log_info "配置文件检查通过"
}

# 加载环境变量
load_env() {
    log_info "加载环境变量..."

    if [ -f ".env" ]; then
        set -a
        source .env
        set +a
        log_info "已加载 .env 文件"
    else
        log_warn "未找到 .env 文件，使用默认配置"
    fi
}
# 部署前检查
pre_deploy_check() {
    log_step "部署前检查..."

    # 1. 检查磁盘空间（至少需要 2GB 可用空间）
    log_info "检查磁盘空间..."
    # 检查根目录磁盘空间（兼容 Docker 和 Podman）
    local available_space
    available_space=$(df -h / 2>/dev/null | tail -1 | awk '{print $4}' | grep -oE '[0-9]+') || true
    if [ -z "$available_space" ]; then
        log_warn "无法检测磁盘空间，跳过检查"
    elif [ "$available_space" -lt 2 ]; then
        log_error "磁盘空间不足：${available_space}G（需要至少 2G）"
        return 1
    else
        log_info "磁盘空间充足：${available_space}G"
    fi

    # 2. 检查是否有其他部署进程在运行
    log_info "检查部署进程..."
    local current_pid=$$
    # 使用 [d]eploy.sh 避免 grep 匹配自身，排除 bash -s（SSH heredoc 进程）
    local deploy_pids
    deploy_pids=$(ps aux | grep "[d]eploy.sh" | grep -v "bash -s" | awk '{print $2}' | grep -v "^${current_pid}$") || true
    if [ -n "$deploy_pids" ]; then
        log_warn "发现其他部署进程：$deploy_pids"
        log_info "尝试清理残留进程..."
        for pid in $deploy_pids; do
            if kill -0 "$pid" 2>/dev/null; then
                kill "$pid" 2>/dev/null || true
                sleep 1
                # 如果进程还在，强制杀死
                if kill -0 "$pid" 2>/dev/null; then
                    kill -9 "$pid" 2>/dev/null || true
                fi
            fi
        done
        log_info "残留进程已清理"
    fi
    log_info "无其他部署进程"

    # 3. 检查 Docker/Podman 服务状态
    log_info "检查容器运行时..."
    if ! $CONTAINER_RUNTIME info > /dev/null 2>&1; then
        log_error "$CONTAINER_RUNTIME 服务未运行或无法访问"
        return 1
    fi
    log_info "$CONTAINER_RUNTIME 服务正常"


    log_info "部署前检查完成"
}


# 初始化服务器环境
init_server() {
    log_step "初始化服务器环境..."

    # 检查是否已有项目目录
    if [ -f "deploy/docker-compose.yml" ]; then
        log_warn "项目目录已存在，跳过初始化"
        return 0
    fi

    # 检查是否在项目根目录
    if [ ! -d "deploy" ]; then
        log_error "请在项目根目录运行此脚本"
        exit 1
    fi

    # 创建 .env 文件
    if [ ! -f ".env" ]; then
        log_info "创建 .env 配置文件..."
        cat > .env << 'ENVEOF'
# 数据库配置
DB_USER=customer_platform
DB_PASSWORD=CHANGE_ME_IN_PRODUCTION
POSTGRES_DB=customer_platform

# 安全密钥 (请生成随机密钥)
JWT_SECRET=CHANGE_ME_IN_PRODUCTION
WEBHOOK_SECRET=CHANGE_ME_IN_PRODUCTION

# 应用配置
APP_ENV=production
DEBUG=false

# 可选: SMTP 配置
# SMTP_HOST=smtp.company.com
# SMTP_PORT=587
# SMTP_USERNAME=noreply@company.com
# SMTP_PASSWORD=

JWT_SECRET=${JWT_SECRET}
WEBHOOK_SECRET=${WEBHOOK_SECRET:-dev-webhook-secret-change-in-production}
EXTERNAL_MYSQL_URL=${EXTERNAL_MYSQL_URL}
# EXTERNAL_API_BASE_URL=
# EXTERNAL_API_TOKEN=
ENVEOF
        log_warn "⚠️  请编辑 .env 文件，修改默认配置（特别是密码和密钥）"
        log_warn "生成随机密钥命令: python -c \"import secrets; print(secrets.token_urlsafe(32))\""
    fi

    log_info "服务器初始化完成"
    log_info "下一步: 编辑 .env 文件，然后运行 ./deploy/scripts/deploy.sh"
}

# 停止旧容器
stop_containers() {
    log_info "停止旧容器..."

    # 1. 先停止所有服务（优雅关闭，等待 10 秒）
    log_info "执行 compose stop..."
    $COMPOSE_CMD -f $COMPOSE_FILE stop -t 10 || true

    # 2. 等待容器完全停止
    sleep 3

    # 3. 移除所有容器（保留数据卷，避免数据丢失）
    log_info "执行 compose down..."
    down_output=$($COMPOSE_CMD -f $COMPOSE_FILE down --remove-orphans 2>&1) || {
        log_warn "compose down 返回非零退出码（可能无容器可停止）"
        log_warn "down 输出: ${down_output}"
    }

    # 4. 强制移除所有 customer-platform- 前缀的容器
    # 使用循环重试：每次尝试删除所有残留容器，直到全部清除或达到最大重试次数
    # 这样可以处理未知名称的孤儿容器和复杂的依赖关系
    log_info "检查并清理所有残留容器..."
    max_attempts=5
    attempt=0
    while [ $attempt -lt $max_attempts ]; do
        remaining=$($CONTAINER_RUNTIME ps -a --format "{{.Names}}" | grep "^customer-platform-" || true)
        if [ -z "$remaining" ]; then
            log_info "所有残留容器已清理"
            break
        fi

        attempt=$((attempt + 1))
        log_info "第 ${attempt}/${max_attempts} 轮清理，发现残留容器:"
        echo "$remaining" | while read -r c; do log_info "  - $c"; done

        # 尝试删除所有残留容器（忽略错误，继续下一轮）
        echo "$remaining" | while read -r c; do
            $CONTAINER_RUNTIME rm -f "$c" 2>&1 || true
        done

        sleep 2
    done

    # 最终检查
    final_remaining=$($CONTAINER_RUNTIME ps -a --format "{{.Names}}" | grep "^customer-platform-" || true)
    if [ -n "$final_remaining" ]; then
        log_error "经过 ${max_attempts} 轮尝试后仍有容器无法删除:"
        echo "$final_remaining"
        return 1
    fi

    log_info "旧容器已停止"
}

# 构建镜像
build_images() {
    log_step "构建 Docker 镜像..."

    $COMPOSE_CMD -f $COMPOSE_FILE build --no-cache

    log_info "镜像构建完成"
}

# ============================================================
# 带超时与重试的镜像拉取
# ------------------------------------------------------------
# 背景：2026-11-03 staging 部署卡死 30 分钟。日志显示 `podman pull` 在
# "Getting image source signatures" 之后 16 个 blob 全部开始拷贝但无一完成，
# 持续 30 分钟无进展直到被外部取消——典型 TCP 半开：连接已建立、服务端不再
# 回数据，podman 不会因此退出，只会无限等待。
# `podman pull --retry` 只在传输**失败返回非零退出码**后重试，无法中断挂起
# 的传输，因此必须由外层 `timeout` 强制中断。
# ============================================================
PULL_TIMEOUT="${PULL_TIMEOUT:-300}"          # 单次拉取超时（秒）
PULL_MAX_RETRIES="${PULL_MAX_RETRIES:-3}"    # 拉取失败重试次数
PULL_RETRY_DELAY="${PULL_RETRY_DELAY:-5}"    # 重试间隔（秒）

# 用 timeout 包裹命令；环境无 timeout/gtimeout 时退化为 bash 看门狗。
# 实现要点（均来自实测踩坑）：
#   1. 不能用「sleep N; touch 标志」判断——命令先结束、sleep 后到点时
#      kill -0 检查与 touch 之间存在调度竞态，曾把成功/失败误判成超时。
#   2. 改用「命令自己的退出码」判定：看门狗只负责发信号，命令被 TERM 杀死的
#      退出码是 143（128+15）、被 KILL 是 137；命令自身正常结束则退出码保持原值。
#      这与 timeout 的契约一致（124 仅由 timeout 包装器返回）。
run_with_timeout() {
    local secs=$1
    shift

    if command -v timeout >/dev/null 2>&1; then
        timeout --signal=TERM --kill-after=30 "$secs" "$@"
        return $?
    fi

    if command -v gtimeout >/dev/null 2>&1; then
        gtimeout --signal=TERM --kill-after=30 "$secs" "$@"
        return $?
    fi

    log_warn "未找到 timeout/gtimeout，改用 bash 看门狗（${secs}s）"

    local cmd_pid watchdog_pid rc

    # 关键实现细节（均来自实测踩坑）：
    #   1. 命令必须在**新的进程组**里运行（set -m 使后台作业自成进程组），
    #      否则 TERM 只发给 subshell、其子进程（如 podman pull）收不到，
    #      曾出现「判定超时后仍白等 30s 且 podman 残留」。
    #   2. 只 trap TERM（SIGKILL 不可捕获，shellcheck SC2173）。
    #   3. 用「-PID」对整个进程组发信号，一次终止命令及其所有子进程。
    set -m
    (
        trap 'exit 143' TERM
        "$@"
    ) &
    cmd_pid=$!
    set +m

    (
        sleep "$secs"
        # 对整个进程组发 TERM；负数 PID 表示进程组
        kill -TERM -- "-${cmd_pid}" 2>/dev/null || kill -TERM "$cmd_pid" 2>/dev/null || true
    ) &
    watchdog_pid=$!

    wait "$cmd_pid" 2>/dev/null
    rc=$?

    # 收尸看门狗，避免 sleep 残留
    pkill -P "$watchdog_pid" 2>/dev/null || true
    kill "$watchdog_pid" 2>/dev/null || true
    wait "$watchdog_pid" 2>/dev/null || true

    # 143 = 被看门狗 TERM，即超时；其余为命令自身退出码
    if [ "$rc" -eq 143 ] || [ "$rc" -eq 137 ]; then
        return 124
    fi

    return "$rc"
}

# 带超时与重试地拉取镜像；成功返回 0，全部重试耗尽返回 1
pull_image_with_retry() {
    local image=$1
    local attempt=1
    local rc

    while [ "$attempt" -le "$PULL_MAX_RETRIES" ]; do
        log_info "拉取镜像（第 ${attempt}/${PULL_MAX_RETRIES} 次，超时 ${PULL_TIMEOUT}s）: ${image}"

        run_with_timeout "$PULL_TIMEOUT" $CONTAINER_RUNTIME pull "$image"
        rc=$?

        if [ "$rc" -eq 0 ]; then
            log_info "镜像拉取成功: ${image}"
            return 0
        fi

        # 124 = timeout 命令的 TERM 退出码；137 = KILL 后退出码
        if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
            log_warn "拉取超时（${PULL_TIMEOUT}s）: ${image}"
        else
            log_warn "拉取失败（exit ${rc}）: ${image}"
        fi

        attempt=$((attempt + 1))
        if [ "$attempt" -le "$PULL_MAX_RETRIES" ]; then
            log_info "等待 ${PULL_RETRY_DELAY}s 后重试..."
            sleep "$PULL_RETRY_DELAY"
        fi
    done

    log_error "镜像拉取失败（已重试 ${PULL_MAX_RETRIES} 次）: ${image}"
    return 1
}

# 确保镜像可用：本地存在则直接复用，缺失时才拉取
# 说明：部署服务器无法直连 Docker Hub，基础镜像由 CI 同步到 GHCR；
#       本地优先可减少部署耗时，并在网络异常时复用缓存。
#       设置 FORCE_PULL_BASE_IMAGES=true 可强制刷新基础镜像。
ensure_image() {
    local image=$1

    if [ "${FORCE_PULL_BASE_IMAGES:-false}" != "true" ] && $CONTAINER_RUNTIME image exists "$image"; then
        log_info "使用本地镜像: ${image}"
        return 0
    fi

    if ! pull_image_with_retry "$image"; then
        log_error "请检查 GHCR 连通性；若基础镜像尚未同步，请先运行 Deploy workflow 的构建任务"
        return 1
    fi
    log_info "已拉取镜像: ${image}"
    return 0
}

# 拉取远程镜像
pull_remote_image() {
    local image_tag=$1
    local backend_image="ghcr.io/${GITHUB_REPOSITORY:-sacrtap/customer_platform_vk}:${image_tag}"
    local frontend_image="ghcr.io/${GITHUB_REPOSITORY:-sacrtap/customer_platform_vk}-frontend:${image_tag}"

    log_step "从 GHCR 拉取后端镜像: ${backend_image}"

    pull_image_with_retry "$backend_image" || {
        log_error "拉取后端镜像失败: ${backend_image}"
        exit 1
    }

    # 重新打标签供 compose 使用
    $CONTAINER_RUNTIME tag "$backend_image" "customer_platform_app:latest"
    log_info "后端镜像已拉取并标记为 customer_platform_app:latest"

    log_step "从 GHCR 拉取前端镜像: ${frontend_image}"

    pull_image_with_retry "$frontend_image" || {
        log_error "拉取前端镜像失败: ${frontend_image}"
        exit 1
    }

    # 重新打标签供 compose 使用
    $CONTAINER_RUNTIME tag "$frontend_image" "customer_platform_frontend:latest"
    log_info "前端镜像已拉取并标记为 customer_platform_frontend:latest"

     # 预拉取 compose 依赖的基础镜像（postgres、redis）
     # 镜像由 CI 同步到 GHCR，部署端只依赖 GHCR（Docker Hub 在部分网络下无法直连）。
     # 本地已有缓存则跳过，缺失时才拉取；拉取失败直接终止，避免后续启动容器时报错难以定位。
     # 注意：这里直接使用 podman pull 而非 podman compose pull，
     # 因为 podman compose 底层调用 docker-compose，会读取 ~/.docker/config.json 的
     # credsStore 触发 macOS Keychain，在 SSH 非交互式会话中报 "keychain cannot be accessed"。
     # podman pull 使用 REGISTRY_AUTH_FILE（文件式认证），不依赖 Keychain。
     log_step "准备基础镜像（postgres、redis）..."
     ensure_image "$POSTGRES_IMAGE" || exit 1
     ensure_image "$REDIS_IMAGE" || exit 1
     log_info "基础镜像准备完成"
}

# 拉取基础镜像
pull_images() {
    log_info "准备基础镜像..."

    ensure_image "$POSTGRES_IMAGE" || exit 1
    ensure_image "$REDIS_IMAGE" || exit 1

    log_info "基础镜像准备完成"
}

# 等待容器健康检查通过
wait_for_healthy() {
    local container_name=$1
    local timeout=${2:-120}
    local waited=0
    local status

    while true; do
        status=$($CONTAINER_RUNTIME inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$container_name" 2>/dev/null || echo "missing")
        case "$status" in
            healthy|none)
                return 0
                ;;
            missing)
                log_error "未找到容器 ${container_name}"
                return 1
                ;;
        esac
        if [ "$waited" -ge "$timeout" ]; then
            log_error "容器 ${container_name} 健康检查超时（${timeout}s，当前状态：${status}）"
            $CONTAINER_RUNTIME logs --tail 50 "$container_name" 2>&1 || true
            return 1
        fi
        sleep 2
        waited=$((waited + 2))
    done
}

# 运行一次性任务容器（migrate / seed / cleanup）
# 注意：不能使用 `compose up <service>`（前台模式会对依赖服务执行 `podman start -a`，
# 永久附加到 db 等长期运行的容器上，导致部署卡死）。
# 也不能用 `compose up -d <service>`：podman-compose 会给容器加 `--requires=<依赖容器>`，
# 而 podman 4.9 在启动已退出依赖链上的容器时会报 "not found in input list"。
# 因此使用 `run --rm --no-deps`：创建临时容器、直接继承 stdout、退出码透传、结束后自动删除。
run_one_shot_service() {
    local service=$1

    log_info "执行一次性任务 ${service}..."
    if ! $COMPOSE_CMD -f $COMPOSE_FILE run --rm --no-deps "$service"; then
        log_error "一次性任务 ${service} 执行失败"
        return 1
    fi
    log_info "一次性任务 ${service} 执行成功"
    return 0
}

# 运行数据库迁移
run_migrations() {
    log_step "运行数据库迁移..."

    # 迁移前强制清理所有相关容器（避免名称冲突）
    # 注意：只删除容器，不删除数据卷，数据不会丢失
    log_info "清理所有相关容器..."
    # 按依赖逆序删除：先删除依赖者，再删除被依赖者
    # 依赖链：nginx→app→db,redis；seed→migrate→app；cleanup→seed→migrate→db
    # 删除顺序：nginx → cleanup → seed → migrate → app → db → redis
    local containers_in_order=(
        "customer-platform-nginx"
        "customer-platform-cleanup"
        "customer-platform-seed"
        "customer-platform-migrate"
        "customer-platform-app"
        "customer-platform-db"
        "customer-platform-redis"
    )
    for container_name in "${containers_in_order[@]}"; do
        if $CONTAINER_RUNTIME ps -a --format "{{.Names}}" | grep -q "^${container_name}$"; then
            log_info "移除容器 ${container_name}..."
            # 先尝试 stop
            $CONTAINER_RUNTIME stop "$container_name" 2>&1 || true
            sleep 1
            # 再尝试 rm（用 if 避免 set -e 导致脚本退出）
            if ! $CONTAINER_RUNTIME rm -f "$container_name" 2>&1; then
                log_warn "容器 ${container_name} 删除失败，等待 3 秒后重试..."
                sleep 3
                if ! $CONTAINER_RUNTIME rm -f "$container_name" 2>&1; then
                    log_error "容器 ${container_name} 仍然无法删除"
                    log_error "请手动登录服务器执行: podman rm -f ${container_name}"
                    return 1
                fi
            fi
            log_info "容器 ${container_name} 已移除"
        fi
    done

    # 清理残留网络（避免 label 不匹配导致 compose up 失败）
    # docker-compose 会按 <project>_<network> 命名网络，若旧网络 label 不匹配会报错
    local network_name="customer_platform_vk_customer-platform-network"
    if $CONTAINER_RUNTIME network ls --format "{{.Name}}" | grep -q "^${network_name}$"; then
        log_info "移除残留网络 ${network_name}..."
        if ! $CONTAINER_RUNTIME network rm "$network_name" 2>&1; then
            log_warn "网络 ${network_name} 删除失败，可能被其他容器占用"
            log_warn "尝试强制删除..."
            # 强制删除（如果有容器连接会失败，但上面已清理所有容器）
            $CONTAINER_RUNTIME network rm -f "$network_name" 2>&1 || true
        fi
        log_info "残留网络已清理"
    fi


    # 一次性任务使用 --no-deps 运行，需要先手动启动并等待依赖服务就绪
    log_info "启动依赖服务（db、redis）..."
    if ! $COMPOSE_CMD -f $COMPOSE_FILE up -d db redis; then
        log_error "启动依赖服务失败！"
        return 1
    fi
    if ! wait_for_healthy customer-platform-db 180; then
        return 1
    fi
    if ! wait_for_healthy customer-platform-redis 180; then
        return 1
    fi
    log_info "依赖服务已就绪"

    # 运行迁移服务（compose 会自动启动依赖的 db 服务并等待 healthcheck）
    if ! run_one_shot_service migrate; then
        log_error "数据库迁移失败！"
        return 1
    fi

    log_info "数据库迁移完成"

    # 迁移后立即校验模型与运行库是否漂移：避免「alembic 成功但模型与库不一致」上线。
    # 与 make db-migrate / CI 同一脚本；遗留对象/索引差异默认忽略，缺表缺列才失败。
    log_step "校验 Schema 漂移..."
    if ! $COMPOSE_CMD -f $COMPOSE_FILE run --rm --no-deps migrate \
        python scripts/check_schema_drift.py; then
        log_error "Schema 漂移校验失败（模型与运行库不一致）！"
        return 1
    fi
    log_info "Schema 漂移校验通过"

    # 运行种子数据（幂等，已存在则跳过）
    log_step "初始化种子数据..."
    if ! run_one_shot_service seed; then
        log_error "种子数据初始化失败！"
        return 1
    fi
    log_info "种子数据初始化完成"

    # 运行弃用权限清理（幂等；删除前校验代码引用，仍被引用则跳过）
    log_step "清理弃用权限..."
    if ! run_one_shot_service cleanup; then
        log_error "弃用权限清理失败！"
        return 1
    fi
    log_info "弃用权限清理完成"
}

# 启动所有服务
start_services() {
    log_step "启动所有服务..."

    $COMPOSE_CMD -f $COMPOSE_FILE up -d app nginx

    log_info "服务启动完成"
}

# 健康检查
health_check() {
    local health_url="${HEALTH_URL:-http://localhost:8082/health}"
    local max_retries="${HEALTH_MAX_RETRIES:-30}"
    local retry_interval="${HEALTH_RETRY_INTERVAL:-2}"

    log_info "健康检查: ${health_url}..."

    local retry_count=0
    while [ $retry_count -lt $max_retries ]; do
        if curl -sf "${health_url}" | grep -q '"healthy"'; then
            log_info "健康检查通过"
            return 0
        fi

        retry_count=$((retry_count + 1))
        log_warn "健康检查失败，重试 ${retry_count}/${max_retries}..."
        sleep "$retry_interval"
    done

    log_error "健康检查失败 (${health_url})"
    return 1
}
# 部署后验证
post_deploy_verify() {
    log_step "部署后验证..."

    # 1. 验证所有服务都在运行
    log_info "检查服务运行状态..."
    local services=("customer-platform-db" "customer-platform-redis" "customer-platform-app" "customer-platform-nginx")
    for service in "${services[@]}"; do
        if ! $CONTAINER_RUNTIME ps --format "{{.Names}}" | grep -q "^${service}$"; then
            log_error "服务 ${service} 未运行"
            return 1
        fi
        log_info "✓ ${service} 运行正常"
    done

    # 2. 验证数据库连接
    log_info "检查数据库连接..."
    if ! $CONTAINER_RUNTIME exec customer-platform-db pg_isready -U ${DB_USER:-user} > /dev/null 2>&1; then
        log_error "数据库连接失败"
        return 1
    fi
    log_info "✓ 数据库连接正常"

    # 3. 验证应用健康端点
    log_info "检查应用健康端点..."
    local max_retries=10
    local retry=0
    while [ $retry -lt $max_retries ]; do
        if curl -f -s http://localhost:8082/health > /dev/null 2>&1; then
            log_info "✓ 应用健康端点响应正常"
            break
        fi
        retry=$((retry + 1))
        if [ $retry -eq $max_retries ]; then
            log_error "应用健康端点无响应（重试 ${max_retries} 次）"
            return 1
        fi
        sleep 3
    done

    # 4. 验证前端可访问
    log_info "检查前端访问..."
    if ! curl -f -s http://localhost:8082 > /dev/null 2>&1; then
        log_error "前端无法访问"
        return 1
    fi
    log_info "✓ 前端访问正常"

    log_info "部署后验证完成"
}


# 显示服务状态
show_status() {
    echo ""
    echo "========================================"
    log_info "服务状态:"
    echo "========================================"
    $COMPOSE_CMD -f $COMPOSE_FILE ps
    echo ""
}

# 显示部署信息
show_info() {
    echo ""
    echo "========================================"
    log_info "✅ 部署完成！"
    echo "========================================"
    echo ""
    echo "📌 服务地址:"
    echo "   应用前端: http://localhost:8082"
    echo "   应用 API: http://localhost:8082/api"
    echo "   健康检查：http://localhost:8082/health"
    echo "   PostgreSQL: localhost:5432"
    echo "   Redis: localhost:6379"
    echo ""
    echo "📌 种子数据:"
    echo "   首次部署后自动创建 admin 账号 (admin/admin123)"
    echo "   如需重置：SSH 运行 python scripts/seed.py --reset"
    echo ""
    echo "📌 常用命令:"
    echo "   查看日志：$COMPOSE_CMD -f $COMPOSE_FILE logs -f app"
    echo "   查看状态：$COMPOSE_CMD -f $COMPOSE_FILE ps"
    echo "   重启服务：$COMPOSE_CMD -f $COMPOSE_FILE restart"
    echo "   停止服务：$COMPOSE_CMD -f $COMPOSE_FILE down"
    echo "   清理资源：$COMPOSE_CMD -f $COMPOSE_FILE down -v"
    echo ""
}

# 清理未使用的资源
cleanup() {
    if [ "${CLEANUP:-false}" = "true" ]; then
        log_info "清理未使用的资源..."

        docker image prune -f 2>/dev/null || podman image prune -f 2>/dev/null || true
        docker volume prune -f 2>/dev/null || podman volume prune -f 2>/dev/null || true

        log_info "清理完成"
    fi
}

# 显示帮助
show_help() {
    echo "用法：$0 [选项] [版本]"
    echo ""
    echo "选项:"
    echo "  --help, -h       显示帮助"
    echo "  --skip-build     跳过镜像构建 (使用已有镜像)"
    echo "  --skip-migrate   跳过数据库迁移"
    echo "  --cleanup        部署后清理未使用资源"
    echo "  --use-remote-image  从 GHCR 拉取预构建镜像 (跳过本地构建)"
    echo "  --init              初始化服务器环境 (首次部署)"
    echo ""
    echo "示例:"
    echo "  $0                    # 完整部署最新版本"
    echo "  $0 v1.0.0             # 部署指定版本"
    echo "  $0 --skip-build       # 跳过构建 (快速部署)"
    echo "  $0 --cleanup v1.0.0   # 部署并清理"
    echo ""
}

# 解析命令行参数
SKIP_BUILD=false
SKIP_MIGRATE=false
CLEANUP=false
USE_REMOTE_IMAGE=false
INIT_MODE=false

while [[ $# -gt 0 ]]; do
    case $1 in
        --help|-h)
            show_help
            exit 0
            ;;
        --skip-build)
            SKIP_BUILD=true
            shift
            ;;
        --skip-migrate)
            SKIP_MIGRATE=true
            shift
            ;;
        --cleanup)
            CLEANUP=true
            shift
            ;;
        --use-remote-image)
            USE_REMOTE_IMAGE=true
            shift
            ;;
        --init)
            INIT_MODE=true
            shift
            ;;
        *)
            VERSION=$1
            shift
            ;;
    esac
done

# 导出环境变量供 compose 使用
export VERSION

# 主函数
main() {
    # 如果是初始化模式，只运行 init_server 然后退出
    if [ "$INIT_MODE" = true ]; then
        init_server
        exit 0
    fi

    log_info "开始部署流程..."
    log_info "部署版本：$VERSION"

    check_dependencies
    check_config
    load_env
    pre_deploy_check

    # 镜像拉取必须放在 stop_containers 之前：
    # 2026-11-03 staging 部署因 podman pull 停滞 30 分钟，而旧容器已 stop/down，
    # 导致新镜像没到位、start_services 从未执行，站点 502 持续整个拉取时长。
    # 先拉镜像可让「网络拉不动」在旧服务仍在运行时快速失败（重试耗尽后 exit 1），
    # 把不可用窗口从「整个 pull 时长」缩短到「重启容器的十几秒」。
    if [ "$USE_REMOTE_IMAGE" = true ]; then
        pull_remote_image "${VERSION}"
    elif [ "$SKIP_BUILD" = false ]; then
        pull_images
        build_images
    fi

    stop_containers

    if [ "$SKIP_MIGRATE" = false ]; then
        run_migrations
    fi

    start_services
    health_check
    post_deploy_verify
    cleanup
    show_status
    show_info

    log_info "🎉 部署成功！"
}

# 执行主函数
main
