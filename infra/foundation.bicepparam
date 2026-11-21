using './foundation.bicep'

param location = readEnvironmentVariable('AZURE_REGION')
param environmentName = readEnvironmentVariable('ACA_ENVIRONMENT')
param postgresName = readEnvironmentVariable('POSTGRES_NAME')
param postgresAdmin = readEnvironmentVariable('POSTGRES_ADMIN')
param postgresAdminPassword = readEnvironmentVariable('POSTGRES_ADMIN_PASSWORD')
