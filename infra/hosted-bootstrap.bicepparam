using './apps.bicep'

param location = 'eastus'
param environmentName = 'fabrikam-env'
param portalName = 'fabrikam-portal'
param workerName = 'fabrikam-worker'
param registryServer = 'acrfabrikammicroapp01.azurecr.io'
param registryPullIdentityId = '/subscriptions/4eef7ddf-db1a-432e-8dce-e923fa38d71a/resourceGroups/rg-microapp/providers/Microsoft.ManagedIdentity/userAssignedIdentities/fabrikam-image-pull'
param webImage = 'acrfabrikammicroapp01.azurecr.io/fabrikam/web@sha256:ca6af293d901f3f193fc8e3b93c1d93a1fab3c017952cf23b15dc9cadbcbcf60'
param backendImage = 'acrfabrikammicroapp01.azurecr.io/fabrikam/backend@sha256:641fd0e7a3d7ea43ef14d2d03c83522784bb3f2a7164a4250f59e609bf8b4b27'
param entraClientId = readEnvironmentVariable('PORTAL_ENTRA_CLIENT_ID')
param entraClientSecret = readEnvironmentVariable('PORTAL_ENTRA_CLIENT_SECRET')
param databaseUrl = readEnvironmentVariable('DATABASE_URL')
param modelEndpoint = readEnvironmentVariable('AZURE_OPENAI_ENDPOINT')
param modelDeployment = readEnvironmentVariable('AZURE_OPENAI_DEPLOYMENT')
param modelApiKey = readEnvironmentVariable('AZURE_OPENAI_API_KEY', 'pending-operator-configuration')
param bootstrap = true
