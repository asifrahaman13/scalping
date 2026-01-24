# CI/CD Pipelines for Smart Money Trading Bot

This directory contains GitHub Actions workflows for continuous integration and deployment of the Smart Money Trading Bot.

## 📋 Workflow Overview

### 🔄 **CI Pipeline** (`ci.yml`)
**Triggers**: Push/PR to main/develop branches
- **Backend Testing**: Python linting, type checking, unit tests
- **Frontend Testing**: JavaScript/TypeScript linting, unit tests, build
- **Docker Build**: Test container builds
- **Security Scan**: Vulnerability scanning with Trivy
- **Code Quality**: Comprehensive code quality checks

### 🚀 **CD Pipeline** (`cd.yml`)
**Triggers**: Push to main/develop, tags, successful CI
- **Build & Push**: Docker images to GitHub Container Registry
- **Staging Deploy**: Automatic deployment to staging environment
- **Production Deploy**: Zero-downtime deployment to production
- **Rollback**: Manual rollback capability

### 🔒 **Security Pipeline** (`security.yml`)
**Triggers**: Daily schedule, push/PR to main/develop
- **Vulnerability Scanning**: Trivy for filesystem and containers
- **Dependency Checks**: Safety (Python), npm audit (Node.js)
- **Security Linting**: Bandit for Python security issues

### ✨ **Code Quality** (`code-quality.yml`)
**Triggers**: Push/PR to main/develop branches
- **Formatting**: Black (Python), Prettier (JavaScript)
- **Linting**: Ruff (Python), ESLint (JavaScript)
- **Import Sorting**: isort (Python)
- **Documentation**: Checks for required docs

### 🎯 **Testing Pipeline** (`test.yml`)
**Triggers**: Push/PR to main/develop branches
- **Unit Tests**: Backend and frontend unit tests with coverage
- **Integration Tests**: Full stack integration testing
- **Performance Tests**: Container performance benchmarks

### 📦 **Release Pipeline** (`release.yml`)
**Triggers**: Git tags (v*)
- **GitHub Releases**: Automated release creation with changelog
- **Docker Images**: Tagged release images
- **Release Notes**: Comprehensive release documentation

### 🔍 **PR Management** (`pr-management.yml`)
**Triggers**: PR events
- **PR Validation**: Title format, size checks, security scans
- **AI Code Review**: Automated code review with ChatGPT
- **Auto-labeling**: Smart PR categorization

## 🔧 **Setup Requirements**

### GitHub Secrets Required

```bash
# Docker Registry
GITHUB_TOKEN                    # Auto-provided

# Deployment (Staging/Production)
STAGING_HOST                    # Server hostname/IP
STAGING_USER                    # SSH username
STAGING_SSH_KEY                 # Private SSH key
STAGING_PORT                    # SSH port (default: 22)

PRODUCTION_HOST                 # Server hostname/IP
PRODUCTION_USER                 # SSH username
PRODUCTION_SSH_KEY              # Private SSH key
PRODUCTION_PORT                 # SSH port (default: 22)

# Notifications
SLACK_WEBHOOK_URL              # For deployment notifications

# AI Code Review
OPENAI_API_KEY                  # For AI-powered code reviews

# Security Scanning
SNYK_TOKEN                      # For Snyk vulnerability scanning
```

### Environment Variables

Create the following environment files on your deployment servers:

**Staging** (`.env.staging`):
```bash
MONGODB_URI=mongodb://admin:password@mongodb:27017/smart_money_staging
REDIS_HOST=redis
REDIS_PORT=6379
COINDCX_API_KEY=your_staging_api_key
COINDCX_API_SECRET=your_staging_api_secret
```

**Production** (`.env.production`):
```bash
MONGODB_URI=mongodb://admin:password@mongodb:27017/smart_money_prod
REDIS_HOST=redis
REDIS_PORT=6379
COINDCX_API_KEY=your_production_api_key
COINDCX_API_SECRET=your_production_api_secret
```

## 🚀 **Usage Guide**

### Creating a Release

1. **Update version in code** (if needed):
   ```bash
   # Update version in package.json, setup.py, etc.
   ```

2. **Create and push a git tag**:
   ```bash
   git tag v1.2.3
   git push origin v1.2.3
   ```

3. **Monitor the release pipeline**:
   - Go to Actions tab in GitHub
   - Check the "Release" workflow
   - Release will be created automatically

### Manual Deployment

**Force staging deployment**:
```bash
git push origin develop
```

**Force production deployment**:
```bash
git push origin main
```

### Rollback

**Manual rollback via GitHub Actions**:
1. Go to Actions tab
2. Find the "CD Pipeline" workflow
3. Click "Run workflow"
4. Select environment to rollback
5. Click "Run workflow"

## 📊 **Monitoring & Alerts**

### Health Checks
- **Application**: `https://yourdomain.com/api/health`
- **Containers**: Docker health checks built into images
- **Database**: MongoDB connection monitoring

### Notifications
- **Slack**: Deployment status notifications
- **GitHub**: PR status checks and reviews

### Logs
- **Application Logs**: Available in Docker containers
- **CI/CD Logs**: Available in GitHub Actions
- **System Logs**: Server system logs

## 🔒 **Security Features**

- **Secret Scanning**: Prevents credential commits
- **Vulnerability Scanning**: Daily security scans
- **Dependency Checks**: Automated dependency updates
- **Container Scanning**: Docker image security scans
- **Access Control**: Branch protection rules

## 🐛 **Troubleshooting**

### Common Issues

**Pipeline not triggering**:
- Check branch names match workflow triggers
- Verify GitHub Actions are enabled for the repository

**Deployment failures**:
- Check SSH keys and server access
- Verify environment variables are set
- Check Docker and docker-compose versions

**Security scan failures**:
- Review vulnerability reports
- Update dependencies to fix issues
- Add exceptions for false positives

### Debugging

**View workflow logs**:
```bash
# Go to GitHub Actions tab
# Click on the failed workflow
# Check the detailed logs
```

**Test locally**:
```bash
# Test Docker builds
docker build -f Dockerfile.backend .
docker build -f Dockerfile.frontend .

# Test with docker-compose
docker-compose config  # Validate compose file
docker-compose up -d
```

## 📈 **Performance Optimization**

### Caching
- **Dependencies**: pip and npm caches
- **Docker Layers**: Multi-stage build optimization
- **Build Artifacts**: GitHub Actions caching

### Parallel Execution
- **Jobs**: Run in parallel where possible
- **Matrix Builds**: Test multiple Python/Node versions
- **Service Dependencies**: Proper service startup ordering

## 🔄 **Workflow Customization**

### Adding New Checks
1. Edit the appropriate workflow file
2. Add new job or step
3. Test locally before committing

### Modifying Triggers
```yaml
on:
  push:
    branches: [ main, develop, staging ]
  pull_request:
    branches: [ main ]
  schedule:
    - cron: '0 2 * * *'  # Daily at 2 AM UTC
```

### Environment-Specific Configs
```yaml
jobs:
  deploy-staging:
    environment:
      name: staging
      url: https://staging.yourdomain.com
    if: github.ref == 'refs/heads/develop'
```

## 📚 **Additional Resources**

- [GitHub Actions Documentation](https://docs.github.com/en/actions)
- [Docker Best Practices](https://docs.docker.com/develop/dev-best-practices/)
- [Security Hardening](https://docs.github.com/en/code-security)
- [Branch Protection Rules](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/defining-the-mergeability-of-pull-requests/managing-a-branch-protection-rule)

## 🤝 **Contributing**

When adding new workflows:
1. Follow naming conventions
2. Add proper documentation
3. Include error handling
4. Test thoroughly before merging
5. Update this README

---

*This CI/CD setup provides enterprise-grade automation for the Smart Money Trading Bot, ensuring code quality, security, and reliable deployments.*