using './apps.bicep'

param location = 'eastus'
param environmentName = 'fabrikam-env'
param portalName = 'fabrikam-portal'
param workerName = 'fabrikam-worker'
param registryServer = 'acrfabrikammicroapp01.azurecr.io'
param registryPullIdentityId = '/subscriptions/4eef7ddf-db1a-432e-8dce-e923fa38d71a/resourceGroups/rg-microapp/providers/Microsoft.ManagedIdentity/userAssignedIdentities/fabrikam-image-pull'
param webImage = 'acrfabrikammicroapp01.azurecr.io/fabrikam/web@sha256:6543e1a534f053806c39e6f625639ea3caa9e03fd2cf346e29a7c77b575e0ef5'
param backendImage = 'acrfabrikammicroapp01.azurecr.io/fabrikam/backend@sha256:76d633a5fe4e535c18c0592fd9ddd670f44198fd75bfe8cce23a2cfd204f7ae5'
param entraClientId = readEnvironmentVariable('PORTAL_ENTRA_CLIENT_ID')
param entraClientSecret = readEnvironmentVariable('PORTAL_ENTRA_CLIENT_SECRET')
param databaseUrl = readEnvironmentVariable('DATABASE_URL')
param modelEndpoint = readEnvironmentVariable('AZURE_OPENAI_ENDPOINT')
param modelDeployment = readEnvironmentVariable('AZURE_OPENAI_DEPLOYMENT')
param modelApiKey = readEnvironmentVariable('AZURE_OPENAI_API_KEY', 'pending-operator-configuration')
param bootstrap = true
param passwordLogin = true
