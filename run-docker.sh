#!/bin/bash

# Smart Money Trading Bot - Docker Runner Script
# This script helps you easily manage the Docker environment

set -e

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Function to print colored output
print_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

print_success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

print_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Check if Docker is installed
check_docker() {
    if ! command -v docker &> /dev/null; then
        print_error "Docker is not installed. Please install Docker first."
        exit 1
    fi

    if ! command -v docker-compose &> /dev/null; then
        print_error "Docker Compose is not installed. Please install Docker Compose first."
        exit 1
    fi
}

# Check if .env file exists
check_env() {
    if [ ! -f ".env" ]; then
        print_warning ".env file not found. Creating from template..."
        if [ -f ".env.example" ]; then
            cp .env.example .env
            print_warning "Please edit .env file with your API keys and configuration."
            print_warning "After editing, run this script again."
            exit 1
        else
            print_error ".env.example file not found. Please create .env file manually."
            exit 1
        fi
    fi
}

# Show usage information
show_usage() {
    echo "Smart Money Trading Bot - Docker Manager"
    echo ""
    echo "Usage: $0 [COMMAND]"
    echo ""
    echo "Commands:"
    echo "  start       Start all services (development)"
    echo "  stop        Stop all services"
    echo "  restart     Restart all services"
    echo "  build       Build all services"
    echo "  logs        Show logs from all services"
    echo "  logs [svc]  Show logs from specific service"
    echo "  shell [svc] Open shell in service container"
    echo "  clean       Remove all containers and volumes"
    echo "  status      Show status of all services"
    echo "  prod-start  Start production stack"
    echo "  prod-stop   Stop production stack"
    echo "  help        Show this help message"
    echo ""
    echo "Services: backend, frontend, mongodb, redis"
    echo ""
    echo "Examples:"
    echo "  $0 start          # Start development environment"
    echo "  $0 logs backend   # Show backend logs"
    echo "  $0 shell frontend # Open shell in frontend container"
    echo "  $0 prod-start     # Start production environment"
}

# Start development environment
start_dev() {
    print_info "Starting development environment..."
    docker-compose up -d
    print_success "Development environment started!"
    print_info "Frontend: http://localhost:3000"
    print_info "MongoDB: localhost:27017"
    print_info "Redis: localhost:6379"
}

# Stop development environment
stop_dev() {
    print_info "Stopping development environment..."
    docker-compose down
    print_success "Development environment stopped!"
}

# Start production environment
start_prod() {
    print_info "Starting production environment..."
    docker-compose -f docker-compose.prod.yml up -d
    print_success "Production environment started!"
    print_info "Application: http://localhost (or your configured domain)"
}

# Stop production environment
stop_prod() {
    print_info "Stopping production environment..."
    docker-compose -f docker-compose.prod.yml down
    print_success "Production environment stopped!"
}

# Show status
show_status() {
    print_info "Service Status:"
    docker-compose ps
}

# Show logs
show_logs() {
    if [ -n "$1" ]; then
        print_info "Showing logs for $1..."
        docker-compose logs -f "$1"
    else
        print_info "Showing logs for all services..."
        docker-compose logs -f
    fi
}

# Open shell in container
open_shell() {
    if [ -z "$1" ]; then
        print_error "Please specify a service name (backend, frontend, mongodb, redis)"
        exit 1
    fi

    case $1 in
        backend)
            print_info "Opening shell in backend container..."
            docker-compose exec backend bash
            ;;
        frontend)
            print_info "Opening shell in frontend container..."
            docker-compose exec frontend sh
            ;;
        mongodb)
            print_info "Opening shell in MongoDB container..."
            docker-compose exec mongodb mongo -u admin -p password smart_money_trading
            ;;
        redis)
            print_info "Opening shell in Redis container..."
            docker-compose exec redis redis-cli
            ;;
        *)
            print_error "Unknown service: $1"
            print_error "Available services: backend, frontend, mongodb, redis"
            exit 1
            ;;
    esac
}

# Clean up
cleanup() {
    print_warning "This will remove all containers, volumes, and networks!"
    read -p "Are you sure? (y/N): " -n 1 -r
    echo
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        print_info "Cleaning up Docker environment..."
        docker-compose down -v --remove-orphans
        docker system prune -f
        print_success "Cleanup completed!"
    else
        print_info "Cleanup cancelled."
    fi
}

# Main script logic
main() {
    check_docker

    case "${1:-help}" in
        start)
            check_env
            start_dev
            ;;
        stop)
            stop_dev
            ;;
        restart)
            stop_dev
            sleep 2
            start_dev
            ;;
        build)
            print_info "Building all services..."
            docker-compose build --no-cache
            print_success "Build completed!"
            ;;
        logs)
            show_logs "$2"
            ;;
        shell)
            open_shell "$2"
            ;;
        clean)
            cleanup
            ;;
        status)
            show_status
            ;;
        prod-start)
            check_env
            start_prod
            ;;
        prod-stop)
            stop_prod
            ;;
        help|--help|-h)
            show_usage
            ;;
        *)
            print_error "Unknown command: $1"
            echo ""
            show_usage
            exit 1
            ;;
    esac
}

# Run main function with all arguments
main "$@"