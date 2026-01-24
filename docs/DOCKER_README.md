# Docker Setup for Smart Money Trading Bot

This guide explains how to run the Smart Money Trading Bot using Docker and Docker Compose.

## Prerequisites

- Docker (version 20.10 or later)
- Docker Compose (version 2.0 or later)
- At least 4GB of available RAM
- At least 10GB of available disk space

## Quick Start (Development)

1. **Clone the repository and navigate to the project directory**
   ```bash
   cd /path/to/smart-money-trading
   ```

2. **Create environment file**
   ```bash
   cp .env.example .env
   # Edit .env with your API keys and configuration
   ```

3. **Start all services**
   ```bash
   docker-compose up -d
   ```

4. **Check service status**
   ```bash
   docker-compose ps
   ```

5. **View logs**
   ```bash
   docker-compose logs -f
   ```

6. **Access the application**
   - Frontend: http://localhost:3000
   - MongoDB: localhost:27017
   - Redis: localhost:6379

## Production Deployment

1. **Create production environment file**
   ```bash
   cp .env .env.prod
   # Edit .env.prod with production values
   ```

2. **Update production docker-compose file**
   ```bash
   # Edit docker-compose.prod.yml with your production settings
   ```

3. **Deploy production stack**
   ```bash
   docker-compose -f docker-compose.prod.yml up -d
   ```

## Service Architecture

### Development Stack
- **Frontend**: Next.js application (Port 3000)
- **Backend**: Python services (No exposed port)
- **MongoDB**: Database (Port 27017)
- **Redis**: Cache/Message Queue (Port 6379)

### Production Stack
- **Frontend**: Next.js with Nginx reverse proxy (Port 80/443)
- **Backend**: Python services (Internal only)
- **MongoDB**: Database (Internal only)
- **Redis**: Cache (Internal only)
- **Nginx**: Reverse proxy and load balancer

## Environment Variables

### Required for Backend
```bash
# CoinDCX API
COINDCX_API_KEY=your_api_key
COINDCX_API_SECRET=your_api_secret

# Database
MONGODB_URI=mongodb://admin:password@mongodb:27017/smart_money_trading?authSource=admin
DATABASE_NAME=smart_money_trading

# Redis
REDIS_HOST=redis
REDIS_PORT=6379
REDIS_PASSWORD=your_redis_password
```

### Required for Frontend
```bash
# API Configuration
NEXT_PUBLIC_API_URL=http://localhost:3000/api

# Database (for direct API calls)
MONGODB_URI=mongodb://admin:password@mongodb:27017/smart_money_trading?authSource=admin
```

## Docker Commands

### Development
```bash
# Start all services
docker-compose up -d

# Stop all services
docker-compose down

# Rebuild and restart
docker-compose up -d --build

# View logs
docker-compose logs -f [service_name]

# Access container shell
docker-compose exec backend bash
docker-compose exec frontend sh
```

### Production
```bash
# Start production stack
docker-compose -f docker-compose.prod.yml up -d

# Stop production stack
docker-compose -f docker-compose.prod.yml down

# Scale services (if needed)
docker-compose -f docker-compose.prod.yml up -d --scale backend=3
```

## Database Management

### Access MongoDB
```bash
# Development
docker-compose exec mongodb mongo -u admin -p password smart_money_trading

# Production
docker-compose -f docker-compose.prod.yml exec mongodb mongo -u admin -p password smart_money_trading
```

### Backup Database
```bash
# Create backup
docker-compose exec mongodb mongodump -u admin -p password --db smart_money_trading --out /backup

# Copy backup to host
docker cp $(docker-compose ps -q mongodb):/backup ./mongodb_backup
```

### Restore Database
```bash
# Copy backup to container
docker cp ./mongodb_backup $(docker-compose ps -q mongodb):/backup

# Restore from backup
docker-compose exec mongodb mongorestore -u admin -p password /backup
```

## Troubleshooting

### Common Issues

1. **Port already in use**
   ```bash
   # Find process using port
   lsof -i :3000
   # Kill process or change port in docker-compose.yml
   ```

2. **Permission denied**
   ```bash
   # Fix file permissions
   sudo chown -R $USER:$USER .
   ```

3. **Container fails to start**
   ```bash
   # Check logs
   docker-compose logs [service_name]

   # Rebuild without cache
   docker-compose build --no-cache [service_name]
   ```

4. **Database connection issues**
   ```bash
   # Check MongoDB logs
   docker-compose logs mongodb

   # Test connection
   docker-compose exec backend python -c "import motor; print('MongoDB connected')"
   ```

### Health Checks

```bash
# Check all services health
docker-compose ps

# Check specific service logs
docker-compose logs backend
docker-compose logs frontend
docker-compose logs mongodb
docker-compose logs redis
```

## Security Considerations

### Development
- MongoDB and Redis ports are exposed for development convenience
- Use strong passwords in `.env` file
- Don't commit `.env` file to version control

### Production
- MongoDB and Redis are not exposed externally
- All traffic goes through Nginx reverse proxy
- SSL/TLS should be configured for HTTPS
- Use environment variables for all secrets
- Regularly update Docker images for security patches

## Performance Optimization

### Resource Limits
```yaml
# Add to docker-compose.yml services
deploy:
  resources:
    limits:
      cpus: '1.0'
      memory: 1G
    reservations:
      cpus: '0.5'
      memory: 512M
```

### Database Optimization
- Enable MongoDB authentication
- Configure Redis persistence
- Set up database indexes for better query performance
- Monitor database size and clean up old data

## Monitoring

### Application Logs
```bash
# View all logs
docker-compose logs -f

# View specific service logs
docker-compose logs -f backend
docker-compose logs -f frontend
```

### System Monitoring
```bash
# Container resource usage
docker stats

# Disk usage
docker system df

# Clean up unused resources
docker system prune -a
```

## Backup Strategy

1. **Database Backups**
   - Schedule regular MongoDB dumps
   - Store backups in external storage
   - Test restore procedures regularly

2. **Configuration Backups**
   - Backup `.env` files securely
   - Version control configuration changes
   - Document all environment variables

3. **Container Images**
   - Tag important versions
   - Use registry for image storage
   - Implement CI/CD for automated builds

## Support

If you encounter issues:
1. Check the logs: `docker-compose logs -f`
2. Verify environment variables are set correctly
3. Ensure all required ports are available
4. Check network connectivity between containers
5. Review the troubleshooting section above

For more help, check the main project documentation or create an issue in the repository.