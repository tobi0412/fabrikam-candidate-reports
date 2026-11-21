using './apps.bicep'

param location = readEnvironmentVariable('AZURE_REGION')
param environmentName = readEnvironmentVariable('ACA_ENVIRONMENT')
param portalName = readEnvironmentVariable('PORTAL_NAME')
param workerName = readEnvironmentVariable('WORKER_NAME')
param webImage = readEnvironmentVariable('WEB_IMAGE')
param backendImage = readEnvironmentVariable('BACKEND_IMAGE')
param registryServer = readEnvironmentVariable('ACR_LOGIN_SERVER')
param registryPullIdentityId = readEnvironmentVariable('ACR_PULL_IDENTITY_ID')
param modelEndpoint = readEnvironmentVariable('AZURE_OPENAI_ENDPOINT')
param modelDeployment = readEnvironmentVariable('AZURE_OPENAI_DEPLOYMENT')
param bootstrap = bool(readEnvironmentVariable('BOOTSTRAP', 'false'))
param databaseUrl = readEnvironmentVariable('DATABASE_URL')
param modelApiKey = readEnvironmentVariable('AZURE_OPENAI_API_KEY')

param entraClientId = readEnvironmentVariable('PORTAL_ENTRA_CLIENT_ID')
param entraClientSecret = readEnvironmentVariable('PORTAL_ENTRA_CLIENT_SECRET')
