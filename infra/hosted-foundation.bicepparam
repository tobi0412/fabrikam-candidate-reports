using './foundation.bicep'

param location = 'eastus'
param postgresLocation = 'centralus'
param environmentName = 'fabrikam-env'
param postgresName = 'fabrikam-pg-53a91264'
param postgresAdmin = 'fabrikamadmin'
param postgresAdminPassword = readEnvironmentVariable('POSTGRES_ADMIN_PASSWORD')
