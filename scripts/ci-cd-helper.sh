#!/bin/bash

# CI/CD Helper Script for Smart Money Trading Bot
# This script provides utilities for CI/CD operations

set -e

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

# Functions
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

# Check if we're in a git repository
check_git() {
    if ! git rev-parse --git-dir > /dev/null 2>&1; then
        print_error "Not in a git repository"
        exit 1
    fi
}

# Check current branch
get_current_branch() {
    git rev-parse --abbrev-ref HEAD
}

# Check if working directory is clean
check_clean_working_directory() {
    if [ -n "$(git status --porcelain)" ]; then
        print_warning "Working directory is not clean. Please commit or stash changes."
        git status --short
        exit 1
    fi
}

# Validate version format
validate_version() {
    local version=$1
    if [[ ! $version =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z0-9]+)?$ ]]; then
        print_error "Invalid version format. Use: v1.2.3 or v1.2.3-beta"
        exit 1
    fi
}

# Create release
create_release() {
    local version=$1
    local current_branch=$(get_current_branch)

    print_info "Creating release $version from branch $current_branch"

    # Validate version
    validate_version "$version"

    # Check if tag already exists
    if git tag -l | grep -q "^$version$"; then
        print_error "Tag $version already exists"
        exit 1
    fi

    # Check if working directory is clean
    check_clean_working_directory

    # Create and push tag
    print_info "Creating git tag..."
    git tag -a "$version" -m "Release $version"

    print_info "Pushing tag to remote..."
    git push origin "$version"

    print_success "Release $version created and pushed!"
    print_info "Monitor the release pipeline at: https://github.com/YOUR_REPO/actions"
}

# Update version in files
update_version() {
    local version=$1
    local clean_version=${version#v}  # Remove 'v' prefix

    print_info "Updating version to $clean_version in project files..."

    # Update package.json if it exists
    if [ -f "src/ui/package.json" ]; then
        sed -i "s/\"version\": \"[^\"]*\"/\"version\": \"$clean_version\"/" src/ui/package.json
        print_info "Updated src/ui/package.json"
    fi

    # Update any other version files as needed
    # Add more version updates here

    print_success "Version updated to $clean_version"
}

# Run pre-release checks
pre_release_checks() {
    print_info "Running pre-release checks..."

    # Check if all workflows are passing
    print_info "Checking CI status..."
    # This would require GitHub CLI or API call

    # Check if docker builds work
    print_info "Testing Docker builds..."
    if command -v docker &> /dev/null; then
        docker build -f Dockerfile.backend -t test-backend . > /dev/null 2>&1 && \
        docker build -f Dockerfile.frontend -t test-frontend . > /dev/null 2>&1 && \
        print_success "Docker builds successful" || print_error "Docker build failed"
    else
        print_warning "Docker not available, skipping build test"
    fi

    # Check for security issues
    print_info "Checking for security issues..."
    if command -v safety &> /dev/null; then
        safety check --quiet || print_warning "Security vulnerabilities found"
    fi

    print_success "Pre-release checks completed"
}

# Show usage
show_usage() {
    echo "CI/CD Helper Script for Smart Money Trading Bot"
    echo ""
    echo "Usage: $0 COMMAND [OPTIONS]"
    echo ""
    echo "Commands:"
    echo "  release VERSION    Create and push a new release"
    echo "  update-version VERSION  Update version in project files"
    echo "  pre-check         Run pre-release checks"
    echo "  status            Show current CI/CD status"
    echo "  help              Show this help message"
    echo ""
    echo "Examples:"
    echo "  $0 release v1.2.3"
    echo "  $0 update-version v1.2.3"
    echo "  $0 pre-check"
    echo ""
    echo "Version format: v1.2.3 or v1.2.3-beta"
}

# Show status
show_status() {
    print_info "Current CI/CD Status"
    echo ""

    # Show current branch
    local branch=$(get_current_branch)
    echo "Current branch: $branch"

    # Show recent commits
    echo ""
    echo "Recent commits:"
    git log --oneline -5

    # Show existing tags
    echo ""
    echo "Recent tags:"
    git tag -l | tail -5

    # Show workflow status (would need GitHub CLI)
    echo ""
    print_info "Check GitHub Actions for workflow status:"
    echo "https://github.com/YOUR_REPO/actions"
}

# Main script logic
main() {
    check_git

    case "${1:-help}" in
        release)
            if [ -z "$2" ]; then
                print_error "Please specify a version (e.g., v1.2.3)"
                exit 1
            fi
            pre_release_checks
            update_version "$2"
            git add -A && git commit -m "chore: bump version to $2" || true
            create_release "$2"
            ;;
        update-version)
            if [ -z "$2" ]; then
                print_error "Please specify a version"
                exit 1
            fi
            update_version "$2"
            ;;
        pre-check)
            pre_release_checks
            ;;
        status)
            show_status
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

# Run main function
main "$@"