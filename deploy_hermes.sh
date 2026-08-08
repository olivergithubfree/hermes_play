#!/usr/bin/env bash
set -euo pipefail

# ============================================================
# Hermes Agent + Web UI — Docker Compose 一键部署
# 项目: https://github.com/NousResearch/hermes-agent
# WebUI: https://github.com/nesquena/hermes-webui
# ============================================================

# ---- 路径 ----
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.yml"
ENV_FILE="$SCRIPT_DIR/.env"

# ---- 配置变量 ----
HERMES_DATA_DIR="${HOME}/.hermes"
HERMES_CONTAINER_OLD="hermes"          # 旧 docker run 容器名
HERMES_CONTAINER_NEW="hermes-agent"    # 新 compose 容器名
GATEWAY_PORT="${GATEWAY_PORT:-8642}"
DASHBOARD_PORT="${DASHBOARD_PORT:-9119}"
WEBUI_PORT="${WEBUI_PORT:-8787}"
API_SERVER_KEY="${API_SERVER_KEY:-}"
DASHBOARD_USER="${DASHBOARD_USER:-admin}"
DASHBOARD_PASS="${DASHBOARD_PASS:-}"
WEBUI_PASSWORD="${WEBUI_PASSWORD:-}"
HERMES_WORKSPACE="${HERMES_WORKSPACE:-${HOME}/workspace}"

# ---- 颜色 ----
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'

info()    { echo -e "${BLUE}[INFO]${NC}  $*"; }
success() { echo -e "${GREEN}[OK]${NC}    $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC}  $*"; }
error()   { echo -e "${RED}[ERROR]${NC} $*"; }
step()    { echo -e "\n${CYAN}${BOLD}==>${NC} ${BOLD}$*${NC}"; }

banner() {
  echo -e "${CYAN}"
  echo "  ╔══════════════════════════════════════════╗"
  echo "  ║     Hermes Agent + Web UI — Deploy       ║"
  echo "  ║  Self-Improving AI Agent by Nous Research ║"
  echo "  ╚══════════════════════════════════════════╝"
  echo -e "${NC}"
}

# ---- 前置检查 ----
check_prerequisites() {
  step "检查前置条件..."

  if ! command -v docker &>/dev/null; then
    error "未检测到 Docker，请先安装 Docker Desktop"
    echo "  安装指引: https://docs.docker.com/get-docker/"
    exit 1
  fi
  success "Docker: $(docker --version)"

  if docker compose version &>/dev/null 2>&1; then
    success "Docker Compose (plugin): $(docker compose version --short 2>/dev/null || echo 'ok')"
  else
    error "未检测到 docker compose 插件，请升级 Docker Desktop"
    exit 1
  fi

  if ! docker info &>/dev/null 2>&1; then
    error "Docker 未运行，请启动 Docker Desktop"
    exit 1
  fi
  success "Docker 守护进程运行正常"

  for port in "$GATEWAY_PORT" "$DASHBOARD_PORT" "$WEBUI_PORT"; do
    if lsof -i ":$port" -sTCP:LISTEN &>/dev/null 2>&1; then
      warn "端口 $port 已被占用"
    fi
  done
}

# ---- 准备数据目录 ----
prepare_directories() {
  step "准备数据目录..."
  mkdir -p "$HERMES_DATA_DIR"
  success "数据目录: $HERMES_DATA_DIR"
}

# ---- 运行初始化向导 ----
run_setup() {
  if [ -f "$HERMES_DATA_DIR/config.yaml" ]; then
    success "检测到已有配置文件，跳过初始化向导"
    NEED_SETUP=false
    return 0
  fi

  warn "未检测到配置文件"
  NEED_SETUP=true

  if [ ! -t 0 ]; then
    info "非交互式环境，跳过配置向导。启动后可手动配置。"
    return 0
  fi

  read -rp "  运行配置向导？[Y/n] " answer
  if [[ "$answer" =~ ^[Nn] ]]; then
    return 0
  fi

  docker run -it --rm \
    -v "$HERMES_DATA_DIR:/opt/data" \
    nousresearch/hermes-agent:latest setup
}

# ---- 拉取镜像 ----
pull_images() {
  step "拉取最新镜像..."
  cd "$SCRIPT_DIR"
  docker compose -f "$COMPOSE_FILE" pull
  success "镜像拉取完成"
}

# ---- 从旧容器迁移密钥 ----
migrate_from_old_container() {
  if ! docker ps -a --format '{{.Names}}' | grep -q "^${HERMES_CONTAINER_OLD}$"; then
    return 0
  fi

  step "检测到旧容器 ${HERMES_CONTAINER_OLD}，准备迁移..."

  # 提取 API Key
  if [ -z "$API_SERVER_KEY" ] && [ -f "$HERMES_DATA_DIR/.api_key" ]; then
    API_SERVER_KEY=$(cat "$HERMES_DATA_DIR/.api_key")
    info "从 .api_key 读取 API Key: ${API_SERVER_KEY:0:16}..."
  elif [ -z "$API_SERVER_KEY" ]; then
    API_SERVER_KEY=$(docker inspect "$HERMES_CONTAINER_OLD" \
      --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null \
      | grep '^API_SERVER_KEY=' | head -1 | cut -d= -f2- || true)
    [ -n "$API_SERVER_KEY" ] && info "从旧容器提取 API Key: ${API_SERVER_KEY:0:16}..."
  fi

  # 提取 Dashboard 密码
  if [ -z "$DASHBOARD_PASS" ]; then
    DASHBOARD_PASS=$(docker inspect "$HERMES_CONTAINER_OLD" \
      --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null \
      | grep '^HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=' | head -1 | cut -d= -f2- || true)
    [ -n "$DASHBOARD_PASS" ] && info "从旧容器提取 Dashboard 密码"
  fi

  # 提取 Dashboard 用户名
  if [ "$DASHBOARD_USER" = "admin" ]; then
    local old_user
    old_user=$(docker inspect "$HERMES_CONTAINER_OLD" \
      --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null \
      | grep '^HERMES_DASHBOARD_BASIC_AUTH_USERNAME=' | head -1 | cut -d= -f2- || true)
    [ -n "$old_user" ] && DASHBOARD_USER="$old_user"
  fi
}

# ---- 生成 / 写入 .env ----
write_env_file() {
  step "生成 .env 配置文件..."

  # 如果 API Key 仍未设置，生成新的
  if [ -z "$API_SERVER_KEY" ]; then
    API_SERVER_KEY=$(openssl rand -hex 32)
    info "已生成 API Server Key: ${API_SERVER_KEY:0:16}..."
  fi

  if [ -z "$DASHBOARD_PASS" ]; then
    DASHBOARD_PASS=$(openssl rand -base64 12 | tr -d '+/=' | head -c 16)
    info "已生成 Dashboard 密码"
  fi

  cat > "$ENV_FILE" << EOF
# Hermes Docker Compose 环境变量
# 自动生成于 $(date "+%Y-%m-%d %H:%M:%S")，请勿提交到 Git

GATEWAY_PORT=$GATEWAY_PORT
DASHBOARD_PORT=$DASHBOARD_PORT
WEBUI_PORT=$WEBUI_PORT

# API 认证密钥
API_SERVER_KEY=$API_SERVER_KEY

# Dashboard 认证
DASHBOARD_USER=$DASHBOARD_USER
DASHBOARD_PASS=$DASHBOARD_PASS

# WebUI 密码（留空则自动生成 Token 登录）
WEBUI_PASSWORD=$WEBUI_PASSWORD

# macOS 文件权限 (Host UID/GID)
UID=$(id -u)
GID=$(id -g)

# Hermes 数据目录
HERMES_DATA_DIR=$HERMES_DATA_DIR

# WebUI Workspace（文件浏览/编辑目录）
HERMES_WORKSPACE=$HERMES_WORKSPACE
EOF

  chmod 600 "$ENV_FILE"
  success ".env 已生成 ($ENV_FILE)"
}

# ---- 停止旧容器 ----
cleanup_old() {
  step "清理旧容器..."

  if docker ps -a --format '{{.Names}}' | grep -q "^${HERMES_CONTAINER_OLD}$"; then
    info "停止旧容器 $HERMES_CONTAINER_OLD ..."
    docker stop "$HERMES_CONTAINER_OLD" >/dev/null 2>&1 || true
    docker rm "$HERMES_CONTAINER_OLD" >/dev/null 2>&1 || true
    success "旧容器已清理"
  else
    info "无旧容器"
  fi

  # 确保 compose 容器没有残留
  cd "$SCRIPT_DIR"
  if docker compose -f "$COMPOSE_FILE" ps -q 2>/dev/null | grep -q .; then
    info "停止已有 compose 容器..."
    docker compose -f "$COMPOSE_FILE" down --remove-orphans
  fi
}

# ---- 启动服务 ----
start_services() {
  step "启动 Hermes Agent + Web UI..."

  cd "$SCRIPT_DIR"
  docker compose -f "$COMPOSE_FILE" up -d

  # 修复 webui-venv 卷权限（首次创建时 Docker 默认为 root）
  local venv_vol="hermes_webui-venv"
  if docker volume ls -q | grep -q "^${venv_vol}$"; then
    local uid="${UID:-$(id -u)}"
    local gid="${GID:-$(id -g)}"
    docker run --rm -v "${venv_vol}:/venv" alpine chown -R "${uid}:${gid}" /venv 2>/dev/null || true
  fi

  success "容器已启动"
}

# ---- 健康检查 ----
health_check() {
  step "等待服务就绪..."

  local max_attempts=30
  local attempt=1

  while [ $attempt -le $max_attempts ]; do
    if curl -s "http://localhost:${GATEWAY_PORT}/health" >/dev/null 2>&1; then
      success "Gateway 健康检查通过 (port $GATEWAY_PORT)"
      break
    fi
    sleep 2
    attempt=$((attempt + 1))
  done

  if [ $attempt -gt $max_attempts ]; then
    warn "Gateway 健康检查超时，请手动检查: docker compose logs hermes-agent"
  fi

  # WebUI
  attempt=1
  while [ $attempt -le 15 ]; do
    if curl -s "http://localhost:${WEBUI_PORT}" >/dev/null 2>&1; then
      success "WebUI 就绪 (port $WEBUI_PORT)"
      return 0
    fi
    sleep 2
    attempt=$((attempt + 1))
  done
  warn "WebUI 启动较慢，请稍后访问 http://localhost:${WEBUI_PORT}"
}

# ---- 部署摘要 ----
print_summary() {
  local local_ip
  local_ip=$(ipconfig getifaddr en0 2>/dev/null || echo "127.0.0.1")

  echo ""
  echo -e "${GREEN}${BOLD}══════════════════════════════════════════════════════════════${NC}"
  echo -e "${GREEN}${BOLD}  Hermes Agent + Web UI 部署成功！${NC}"
  echo -e "${GREEN}${BOLD}══════════════════════════════════════════════════════════════${NC}"
  echo ""
  echo -e "  ${BOLD}🔗 访问入口:${NC}"
  echo -e "  ├─ Web UI:      ${CYAN}http://${local_ip}:${WEBUI_PORT}${NC}"
  echo -e "  ├─ Dashboard:   ${CYAN}http://${local_ip}:${DASHBOARD_PORT}${NC}"
  echo -e "  ├─ Gateway API: ${CYAN}http://${local_ip}:${GATEWAY_PORT}${NC}"
  echo -e "  └─ Health:      ${CYAN}http://${local_ip}:${GATEWAY_PORT}/health${NC}"
  echo ""
  echo -e "  ${BOLD}🔑 认证信息:${NC}"
  echo -e "  ├─ Dashboard 用户名: ${CYAN}$DASHBOARD_USER${NC}"
  echo -e "  ├─ Dashboard 密码:   ${CYAN}$DASHBOARD_PASS${NC}"
  echo -e "  └─ API Server Key:   ${CYAN}${API_SERVER_KEY:0:16}...${NC}"
  if [ -n "$WEBUI_PASSWORD" ]; then
    echo -e "  └─ WebUI 密码:       ${CYAN}${WEBUI_PASSWORD}${NC}"
  else
    echo -e "  └─ WebUI 首次访问自动生成 Token（见日志）"
  fi
  echo ""
  echo -e "  ${BOLD}💾 数据目录: ${CYAN}$HERMES_DATA_DIR${NC}"
  echo ""
  echo -e "  ${BOLD}📋 常用命令:${NC}"
  echo -e "  ├─ 查看日志:      ${YELLOW}docker compose -f $COMPOSE_FILE logs -f${NC}"
  echo -e "  ├─ 停止服务:      ${YELLOW}docker compose -f $COMPOSE_FILE down${NC}"
  echo -e "  ├─ 启动服务:      ${YELLOW}docker compose -f $COMPOSE_FILE up -d${NC}"
  echo -e "  ├─ 升级版本:      ${YELLOW}bash $0 --upgrade${NC}"
  echo ""
  echo -e "  ${BOLD}🔌 接入第三方客户端:${NC}"
  echo -e "  ├─ API Endpoint:  ${CYAN}http://${local_ip}:${GATEWAY_PORT}/v1${NC}"
  echo -e "  └─ API Key:       ${CYAN}$API_SERVER_KEY${NC}"
  echo ""
  echo -e "${GREEN}${BOLD}══════════════════════════════════════════════════════════════${NC}"
}

# ---- 升级模式 ----
do_upgrade() {
  step "升级 Hermes 到最新版本..."

  cd "$SCRIPT_DIR"

  # 加载已有配置
  if [ -f "$ENV_FILE" ]; then
    set -a; source "$ENV_FILE"; set +a
  fi

  docker compose -f "$COMPOSE_FILE" down
  docker compose -f "$COMPOSE_FILE" pull
  docker compose -f "$COMPOSE_FILE" up -d

  sleep 5
  health_check

  success "升级完成!"
  echo ""
  print_summary
  exit 0
}

# ---- 主流程 ----
main() {
  banner

  case "${1:-}" in
    --upgrade)
      do_upgrade
      ;;
    --help|-h)
      echo "用法: bash $0 [--upgrade] [--help]"
      echo ""
      echo "  (无参数)     部署 Hermes Agent + Web UI"
      echo "  --upgrade    升级到最新版本（保留数据）"
      echo "  --help       显示此帮助信息"
      echo ""
      echo "服务端口 (可通过环境变量覆盖):"
      echo "  GATEWAY_PORT   Gateway + API (默认: 8642)"
      echo "  DASHBOARD_PORT Dashboard (默认: 9119)"
      echo "  WEBUI_PORT     Web Chat UI (默认: 8787)"
      echo ""
      echo "配置文件: $ENV_FILE"
      exit 0
      ;;
  esac

  check_prerequisites
  prepare_directories
  run_setup
  migrate_from_old_container
  write_env_file
  pull_images
  cleanup_old
  start_services
  sleep 5
  health_check

  # 持久化 API Key
  echo "$API_SERVER_KEY" > "$HERMES_DATA_DIR/.api_key"
  chmod 600 "$HERMES_DATA_DIR/.api_key"

  print_summary
}

main "$@"
