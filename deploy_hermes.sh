#!/usr/bin/env bash
set -euo pipefail

# ============================================================
# Hermes Agent - Docker 一键部署脚本
# 项目: https://github.com/NousResearch/hermes-agent
# 文档: https://hermes-agent.nousresearch.com/docs
# ============================================================

# ---- 颜色定义 ----
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m'

# ---- 配置变量 ----
HERMES_DATA_DIR="${HOME}/.hermes"
HERMES_CONTAINER_NAME="hermes"
HERMES_IMAGE="nousresearch/hermes-agent:latest"
GATEWAY_PORT="${GATEWAY_PORT:-8642}"
DASHBOARD_PORT="${DASHBOARD_PORT:-9119}"
API_SERVER_KEY="${API_SERVER_KEY:-}"
DASHBOARD_USER="${DASHBOARD_USER:-admin}"
DASHBOARD_PASS="${DASHBOARD_PASS:-}"

# ---- 辅助函数 ----
info()    { echo -e "${BLUE}[INFO]${NC}  $*"; }
success() { echo -e "${GREEN}[OK]${NC}    $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC}  $*"; }
error()   { echo -e "${RED}[ERROR]${NC} $*"; }
step()    { echo -e "\n${CYAN}${BOLD}==>${NC} ${BOLD}$*${NC}"; }

banner() {
  echo -e "${CYAN}"
  echo "  ╔══════════════════════════════════════════╗"
  echo "  ║        Hermes Agent - Docker Deploy      ║"
  echo "  ║    Self-Improving AI Agent by Nous Research ║"
  echo "  ╚══════════════════════════════════════════╝"
  echo -e "${NC}"
}

# ---- 前置检查 ----
check_prerequisites() {
  step "检查前置条件..."

  if ! command -v docker &>/dev/null; then
    error "未检测到 Docker，请先安装 Docker Desktop 或 Docker Engine"
    echo "  安装指引: https://docs.docker.com/get-docker/"
    exit 1
  fi
  success "Docker: $(docker --version)"

  # 尝试 docker compose (插件) 或 docker-compose (独立)
  if docker compose version &>/dev/null 2>&1; then
    success "Docker Compose (plugin): $(docker compose version --short 2>/dev/null || echo 'ok')"
    COMPOSE_CMD="docker compose"
  elif command -v docker-compose &>/dev/null; then
    success "Docker Compose (standalone): $(docker-compose --version)"
    COMPOSE_CMD="docker-compose"
  else
    error "未检测到 Docker Compose，请安装"
    exit 1
  fi

  # 检查 Docker 是否在运行
  if ! docker info &>/dev/null 2>&1; then
    error "Docker 未运行，请启动 Docker Desktop 或 Docker 服务"
    exit 1
  fi
  success "Docker 守护进程运行正常"

  # 检查端口占用
  for port in "$GATEWAY_PORT" "$DASHBOARD_PORT"; do
    if lsof -i ":$port" -sTCP:LISTEN &>/dev/null 2>&1; then
      warn "端口 $port 已被占用，部署时可能会冲突"
    fi
  done
}

# ---- 准备数据目录 ----
prepare_directories() {
  step "准备数据目录..."

  mkdir -p "$HERMES_DATA_DIR"
  success "数据目录: $HERMES_DATA_DIR"

  # 检查是否已完成初始化配置
  if [ -f "$HERMES_DATA_DIR/config.yaml" ]; then
    success "检测到已有配置文件，跳过初始化向导"
    NEED_SETUP=false
  else
    warn "未检测到配置文件，需要先运行初始化向导"
    NEED_SETUP=true
  fi
}

# ---- 运行初始化向导 ----
run_setup() {
  if [ "$NEED_SETUP" = false ]; then
    return 0
  fi

  step "运行初始化配置向导..."

  # 检测是否为交互式终端
  if [ ! -t 0 ]; then
    warn "非交互式环境，跳过配置向导"
    info "容器启动后可手动配置: docker exec -it $HERMES_CONTAINER_NAME hermes setup"
    info "或者预先准备 ~/.hermes/config.yaml 配置文件"
    return 0
  fi

  echo ""
  echo -e "  ${YELLOW}接下来将进入 Hermes 交互式配置向导。${NC}"
  echo -e "  ${YELLOW}请准备好你的 LLM API Key（OpenAI / Anthropic / DeepSeek 等）。${NC}"
  echo -e "  ${YELLOW}你也可以选择 Nous Portal 统一订阅（覆盖 300+ 模型）。${NC}"
  echo ""

  read -rp "  现在运行配置向导？[Y/n] " answer
  if [[ "$answer" =~ ^[Nn] ]]; then
    warn "跳过配置向导，容器启动后需手动运行: docker exec -it $HERMES_CONTAINER_NAME hermes setup"
    return 0
  fi

  docker run -it --rm \
    -v "$HERMES_DATA_DIR:/opt/data" \
    "$HERMES_IMAGE" setup

  if [ -f "$HERMES_DATA_DIR/config.yaml" ]; then
    success "配置完成"
  else
    warn "未检测到配置文件，请稍后手动运行: docker exec -it $HERMES_CONTAINER_NAME hermes setup"
  fi
}

# ---- 拉取最新镜像 ----
pull_image() {
  step "拉取最新 Hermes 镜像..."

  if docker pull "$HERMES_IMAGE"; then
    success "镜像拉取完成: $HERMES_IMAGE"
  else
    error "镜像拉取失败，请检查网络连接"
    exit 1
  fi
}

# ---- 生成密钥 ----
generate_secrets() {
  # API Server Key
  if [ -z "$API_SERVER_KEY" ]; then
    API_SERVER_KEY=$(openssl rand -hex 32)
    info "已生成 API Server Key: ${API_SERVER_KEY:0:16}..."
  fi

  # Dashboard 密码
  if [ -z "$DASHBOARD_PASS" ]; then
    DASHBOARD_PASS=$(openssl rand -base64 12 | tr -d '+/=' | head -c 16)
    info "已生成 Dashboard 密码: $DASHBOARD_PASS"
  fi
}

# ---- 停止并清理旧容器 ----
cleanup_old() {
  step "清理旧容器..."

  if docker ps -a --format '{{.Names}}' | grep -q "^${HERMES_CONTAINER_NAME}$"; then
    info "发现已存在的 $HERMES_CONTAINER_NAME 容器，正在停止并删除..."
    docker rm -f "$HERMES_CONTAINER_NAME" >/dev/null 2>&1
    success "旧容器已清理"
  else
    info "无旧容器"
  fi
}

# ---- 启动 Hermes ----
start_hermes() {
  step "启动 Hermes Agent..."

  docker run -d \
    --name "$HERMES_CONTAINER_NAME" \
    --restart unless-stopped \
    -v "$HERMES_DATA_DIR:/opt/data" \
    -p "${GATEWAY_PORT}:8642" \
    -p "${DASHBOARD_PORT}:9119" \
    -e HERMES_DASHBOARD=1 \
    -e API_SERVER_ENABLED=true \
    -e API_SERVER_HOST=0.0.0.0 \
    -e API_SERVER_PORT=8642 \
    -e API_SERVER_KEY="$API_SERVER_KEY" \
    -e API_SERVER_CORS_ORIGINS='*' \
    -e HERMES_DASHBOARD_BASIC_AUTH_USERNAME="$DASHBOARD_USER" \
    -e HERMES_DASHBOARD_BASIC_AUTH_PASSWORD="$DASHBOARD_PASS" \
    -e HERMES_UID="$(id -u)" \
    -e HERMES_GID="$(id -g)" \
    --memory="4g" \
    --cpus="2.0" \
    "$HERMES_IMAGE" gateway run

  success "容器已启动 (ID: $(docker ps -q -f name=$HERMES_CONTAINER_NAME | head -c 12))"
}

# ---- 健康检查 ----
health_check() {
  step "等待服务就绪..."

  local max_attempts=30
  local attempt=1

  while [ $attempt -le $max_attempts ]; do
    if curl -s "http://localhost:${GATEWAY_PORT}/health" >/dev/null 2>&1; then
      local health_json
      health_json=$(curl -s "http://localhost:${GATEWAY_PORT}/health" 2>/dev/null || echo '{"status":"ok"}')
      success "Gateway 健康检查通过: $health_json"
      return 0
    fi
    sleep 2
    attempt=$((attempt + 1))
  done

  warn "健康检查超时，手动检查: curl http://localhost:${GATEWAY_PORT}/health"
  warn "查看日志: docker logs $HERMES_CONTAINER_NAME"
}

# ---- 打印部署摘要 ----
print_summary() {
  local local_ip
  local_ip=$(ipconfig getifaddr en0 2>/dev/null || echo "127.0.0.1")

  echo ""
  echo -e "${GREEN}${BOLD}══════════════════════════════════════════════════════════════${NC}"
  echo -e "${GREEN}${BOLD}  Hermes Agent 部署成功！${NC}"
  echo -e "${GREEN}${BOLD}══════════════════════════════════════════════════════════════${NC}"
  echo ""
  echo -e "  ${BOLD}🔗 访问入口:${NC}"
  echo -e "  ├─ Dashboard:  ${CYAN}http://${local_ip}:${DASHBOARD_PORT}${NC}"
  echo -e "  ├─ Gateway:    ${CYAN}http://${local_ip}:${GATEWAY_PORT}${NC}"
  echo -e "  └─ Health:     ${CYAN}http://${local_ip}:${GATEWAY_PORT}/health${NC}"
  echo ""
  echo -e "  ${BOLD}🔑 认证信息:${NC}"
  echo -e "  ├─ Dashboard 用户名: ${CYAN}$DASHBOARD_USER${NC}"
  echo -e "  ├─ Dashboard 密码:   ${CYAN}$DASHBOARD_PASS${NC}"
  echo -e "  └─ API Server Key:   ${CYAN}$API_SERVER_KEY${NC}"
  echo ""
  echo -e "  ${BOLD}💾 数据目录: ${CYAN}$HERMES_DATA_DIR${NC}"
  echo ""
  echo -e "  ${BOLD}📋 常用命令:${NC}"
  echo -e "  ├─ 查看日志:      ${YELLOW}docker logs -f $HERMES_CONTAINER_NAME${NC}"
  echo -e "  ├─ 进入容器:      ${YELLOW}docker exec -it $HERMES_CONTAINER_NAME bash${NC}"
  echo -e "  ├─ CLI 对话:      ${YELLOW}docker exec -it $HERMES_CONTAINER_NAME hermes${NC}"
  echo -e "  ├─ 重新配置:      ${YELLOW}docker exec -it $HERMES_CONTAINER_NAME hermes setup${NC}"
  echo -e "  ├─ 停止服务:      ${YELLOW}docker stop $HERMES_CONTAINER_NAME${NC}"
  echo -e "  ├─ 启动服务:      ${YELLOW}docker start $HERMES_CONTAINER_NAME${NC}"
  echo -e "  └─ 升级版本:      ${YELLOW}bash $0 --upgrade${NC}"
  echo ""
  echo -e "  ${BOLD}🔌 接入 Open WebUI / LobeChat:${NC}"
  echo -e "  ├─ API Endpoint:  ${CYAN}http://${local_ip}:${GATEWAY_PORT}/v1${NC}"
  echo -e "  └─ API Key:       ${CYAN}$API_SERVER_KEY${NC}"
  echo ""
  echo -e "  ${BOLD}📖 文档:${NC} ${CYAN}https://hermes-agent.nousresearch.com/docs${NC}"
  echo ""
  echo -e "${GREEN}${BOLD}══════════════════════════════════════════════════════════════${NC}"
}

# ---- 升级模式 ----
do_upgrade() {
  step "升级 Hermes 到最新版本..."

  pull_image
  cleanup_old

  # 保留之前的 API Key
  if [ -f "$HERMES_DATA_DIR/.api_key" ]; then
    API_SERVER_KEY=$(cat "$HERMES_DATA_DIR/.api_key")
  fi

  start_hermes
  sleep 5
  health_check

  # 保存 API Key
  echo "$API_SERVER_KEY" > "$HERMES_DATA_DIR/.api_key"
  chmod 600 "$HERMES_DATA_DIR/.api_key"

  success "升级完成!"
  echo ""
  print_summary
  exit 0
}

# ---- 主流程 ----
main() {
  banner

  # 处理命令行参数
  case "${1:-}" in
    --upgrade)
      do_upgrade
      ;;
    --help|-h)
      echo "用法: bash $0 [--upgrade] [--help]"
      echo ""
      echo "  (无参数)     首次部署 Hermes Agent"
      echo "  --upgrade    升级到最新版本（保留数据）"
      echo "  --help       显示此帮助信息"
      echo ""
      echo "环境变量:"
      echo "  GATEWAY_PORT      Gateway 端口 (默认: 8642)"
      echo "  DASHBOARD_PORT    Dashboard 端口 (默认: 9119)"
      echo "  API_SERVER_KEY    API 认证密钥 (默认: 自动生成)"
      echo "  DASHBOARD_USER    Dashboard 用户名 (默认: admin)"
      echo "  DASHBOARD_PASS    Dashboard 密码 (默认: 自动生成)"
      exit 0
      ;;
  esac

  check_prerequisites
  prepare_directories
  run_setup
  pull_image
  generate_secrets
  cleanup_old
  start_hermes
  sleep 5
  health_check

  # 保存 API Key
  echo "$API_SERVER_KEY" > "$HERMES_DATA_DIR/.api_key"
  chmod 600 "$HERMES_DATA_DIR/.api_key"

  print_summary
}

main "$@"
