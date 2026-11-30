#!/bin/bash
# Agent Risk Gateway - Installation Script
# This script sets up the gateway for first-time users.
#
# Usage: curl -sSL https://raw.githubusercontent.com/<org>/Agent-Risk-Gateway/main/install.sh | bash
# Or: ./install.sh

set -e

REPO_URL="${REPO_URL:-https://github.com/create1/Agent-Risk-Gateway.git}"
INSTALL_DIR="${INSTALL_DIR:-$HOME/agent-risk-gateway}"
MIN_PYTHON_VERSION="3.12"
MIN_DOCKER_VERSION="20.10"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

print_banner() {
    echo ""
    echo -e "${BLUE}╔═══════════════════════════════════════════════════╗${NC}"
    echo -e "${BLUE}║       Agent Risk Gateway - Installation           ║${NC}"
    echo -e "${BLUE}╚═══════════════════════════════════════════════════╝${NC}"
    echo ""
}

log_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

log_success() {
    echo -e "${GREEN}[OK]${NC} $1"
}

log_warn() {
    echo -e "${YELLOW}[WARN]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

version_gte() {
    printf '%s\n%s' "$2" "$1" | sort -V -C
}

check_command() {
    command -v "$1" >/dev/null 2>&1
}

check_prerequisites() {
    log_info "Checking prerequisites..."
    local missing=()

    # Check git
    if ! check_command git; then
        missing+=("git")
    else
        log_success "git found"
    fi

    # Check Docker
    if ! check_command docker; then
        missing+=("docker")
    else
        docker_version=$(docker --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | head -1)
        if version_gte "$docker_version" "$MIN_DOCKER_VERSION"; then
            log_success "Docker $docker_version found"
        else
            log_error "Docker $docker_version found, but $MIN_DOCKER_VERSION+ required"
            missing+=("docker $MIN_DOCKER_VERSION+")
        fi
    fi

    # Check Docker Compose
    if docker compose version >/dev/null 2>&1; then
        log_success "Docker Compose (plugin) found"
    elif check_command docker-compose; then
        log_success "Docker Compose (standalone) found"
    else
        missing+=("docker-compose")
    fi

    # Check Python (optional for local development)
    if check_command python3; then
        python_version=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
        if version_gte "$python_version" "$MIN_PYTHON_VERSION"; then
            log_success "Python $python_version found"
        else
            log_warn "Python $python_version found (need $MIN_PYTHON_VERSION+ for local dev)"
        fi
    else
        log_warn "Python not found (optional, for local development)"
    fi

    if [ ${#missing[@]} -gt 0 ]; then
        log_error "Missing required dependencies: ${missing[*]}"
        echo ""
        echo "Please install the missing dependencies and re-run this script."
        echo ""
        echo "Quick install guides:"
        echo "  Docker: https://docs.docker.com/engine/install/"
        echo "  Git:    https://git-scm.com/downloads"
        exit 1
    fi

    log_success "All prerequisites met"
}

clone_or_update_repo() {
    if [ -d "$INSTALL_DIR" ]; then
        log_info "Existing installation found at $INSTALL_DIR"
        read -p "Update existing installation? (y/N) " -n 1 -r
        echo
        if [[ $REPLY =~ ^[Yy]$ ]]; then
            log_info "Updating repository..."
            cd "$INSTALL_DIR"
            git fetch origin
            git pull origin main
            log_success "Repository updated"
        fi
    else
        log_info "Cloning repository to $INSTALL_DIR..."
        git clone "$REPO_URL" "$INSTALL_DIR"
        log_success "Repository cloned"
    fi
}

generate_secrets() {
    cd "$INSTALL_DIR"
    
    if [ ! -f ".env" ]; then
        log_info "Generating environment configuration..."
        
        # Generate secure passwords
        postgres_password=$(openssl rand -base64 24 | tr -dc 'a-zA-Z0-9' | head -c 32)
        secrets_key=$(openssl rand -hex 32)
        
        cat > .env << EOF
# Agent Risk Gateway Configuration
# Generated on $(date -u +"%Y-%m-%dT%H:%M:%SZ")

# Database
POSTGRES_PASSWORD=$postgres_password

# Secrets encryption key (for file-based secrets in dev)
SECRETS_FILE_KEY=$secrets_key

# Logging
LOG_LEVEL=INFO

# Usage Statistics (opt-in, anonymous counts only)
# Set to 'true' to help improve the gateway
USAGE_STATS_ENABLED=false
EOF
        log_success "Generated .env file with secure secrets"
    else
        log_info ".env file already exists, skipping"
    fi
    
    # Create secrets directory
    if [ ! -d "secrets" ]; then
        mkdir -p secrets
        log_success "Created secrets directory"
    fi
    
    # Create config directories
    if [ ! -d "config/agents" ]; then
        mkdir -p config/agents
        log_success "Created config directories"
    fi
}

start_services() {
    cd "$INSTALL_DIR"
    
    log_info "Starting services with Docker Compose..."
    
    # Use sg to run docker compose with docker group if available
    if groups | grep -q docker; then
        docker compose up -d
    else
        log_warn "User not in docker group, trying with sudo..."
        sudo docker compose up -d
    fi
    
    log_success "Services started"
    
    # Wait for services to be healthy
    log_info "Waiting for services to be healthy..."
    local retries=30
    while [ $retries -gt 0 ]; do
        if docker compose ps 2>/dev/null | grep -q "healthy"; then
            break
        fi
        sleep 2
        retries=$((retries - 1))
    done
    
    if [ $retries -eq 0 ]; then
        log_warn "Services may not be fully healthy yet. Run 'gw doctor' to check."
    else
        log_success "Services are healthy"
    fi
}

setup_cli() {
    cd "$INSTALL_DIR"
    
    log_info "Setting up the gw CLI..."
    
    if check_command pip3 || check_command pip; then
        # Try to install locally
        pip_cmd="pip3"
        if ! check_command pip3; then
            pip_cmd="pip"
        fi
        
        # Check if we can install
        if $pip_cmd install -e . --quiet 2>/dev/null; then
            log_success "CLI installed: gw"
        else
            log_warn "Could not install CLI globally. Use: docker compose exec gateway gw"
        fi
    else
        log_warn "pip not found. Use: docker compose exec gateway gw"
    fi
}

initialize_gateway() {
    cd "$INSTALL_DIR"
    
    log_info "Initializing the gateway database..."
    
    # Prompt for admin password
    echo ""
    echo "Create an admin password for the dashboard."
    echo "This password is used to log into the web dashboard."
    echo ""
    
    read -s -p "Admin password: " admin_password
    echo ""
    read -s -p "Confirm password: " admin_password_confirm
    echo ""
    
    if [ "$admin_password" != "$admin_password_confirm" ]; then
        log_error "Passwords do not match"
        exit 1
    fi
    
    if [ ${#admin_password} -lt 8 ]; then
        log_error "Password must be at least 8 characters"
        exit 1
    fi
    
    # Run gw init inside the container
    docker compose exec -T gateway gw init --admin-password "$admin_password" <<< ""
    
    log_success "Gateway initialized"
}

print_next_steps() {
    echo ""
    echo -e "${GREEN}═══════════════════════════════════════════════════${NC}"
    echo -e "${GREEN}       Installation Complete!${NC}"
    echo -e "${GREEN}═══════════════════════════════════════════════════${NC}"
    echo ""
    echo "Next steps:"
    echo ""
    echo "  1. Access the dashboard:"
    echo "     ${BLUE}http://localhost:8000/dashboard${NC}"
    echo ""
    echo "  2. Create your first agent:"
    echo "     ${BLUE}gw agent create my-bot${NC}"
    echo ""
    echo "  3. Apply a policy:"
    echo "     ${BLUE}cp config/agents/example-agent.yaml config/agents/my-bot.yaml${NC}"
    echo "     ${BLUE}# Edit my-bot.yaml with your settings${NC}"
    echo "     ${BLUE}gw agent apply config/agents/my-bot.yaml${NC}"
    echo ""
    echo "  4. Issue a token for your agent:"
    echo "     ${BLUE}gw token issue my-bot${NC}"
    echo ""
    echo "  5. Run diagnostics:"
    echo "     ${BLUE}gw doctor${NC}"
    echo ""
    echo "Documentation: https://github.com/create1/Agent-Risk-Gateway#readme"
    echo "Report issues: https://github.com/create1/Agent-Risk-Gateway/issues"
    echo ""
}

main() {
    print_banner
    
    # Parse arguments
    while [[ $# -gt 0 ]]; do
        case $1 in
            --dir)
                INSTALL_DIR="$2"
                shift 2
                ;;
            --repo)
                REPO_URL="$2"
                shift 2
                ;;
            --skip-init)
                SKIP_INIT=true
                shift
                ;;
            --help|-h)
                echo "Usage: $0 [options]"
                echo ""
                echo "Options:"
                echo "  --dir DIR    Installation directory (default: ~/agent-risk-gateway)"
                echo "  --repo URL   Git repository URL"
                echo "  --skip-init  Skip gateway initialization"
                echo "  --help       Show this help"
                exit 0
                ;;
            *)
                log_error "Unknown option: $1"
                exit 1
                ;;
        esac
    done
    
    check_prerequisites
    clone_or_update_repo
    generate_secrets
    start_services
    setup_cli
    
    if [ "$SKIP_INIT" != "true" ]; then
        initialize_gateway
    fi
    
    print_next_steps
}

main "$@"
