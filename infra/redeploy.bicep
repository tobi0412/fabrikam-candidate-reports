targetScope = 'resourceGroup'

@description('Optional web image reference, pinned by digest. Defaults to the installed image.')
param webImage string?
@description('Hosted evaluation accounts authenticate with the portal.')
param passwordLogin bool = true
@description('Keep ingress internal while switching authentication modes.')
param privatePortal bool = false
@description('Optional backend image reference, pinned by digest. Used by the API and worker.')
param backendImage string?
@description('Approved Entra app registration ID. Override when replacing the hosted registration.')
param entraClientId string = 'a0de32a9-ac53-4935-9b61-36f31f54bb7c'

resource portal 'Microsoft.App/containerApps@2025-01-01' existing = {
  name: 'fabrikam-portal'
}
resource worker 'Microsoft.App/containerApps@2025-01-01' existing = {
  name: 'fabrikam-worker'
}
resource pullIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'fabrikam-image-pull'
}

var currentWeb = first(filter(portal.properties.template!.containers!, c => c.name == 'web'))!
var currentWorker = first(filter(worker.properties.template!.containers!, c => c.name == 'worker'))!

module apps 'apps.bicep' = {
  name: '${deployment().name}-apps'
  params: {
    location: portal.location
    environmentName: 'fabrikam-env'
    portalName: portal.name
    workerName: worker.name
    registryServer: 'acrfabrikammicroapp01.azurecr.io'
    registryPullIdentityId: pullIdentity.id
    webImage: webImage ?? currentWeb.image!
    backendImage: backendImage ?? currentWorker.image!
    passwordLogin: passwordLogin
    privatePortal: privatePortal
    entraClientId: entraClientId
    entraClientSecret: first(filter(portal.listSecrets().value, s => s.name == 'entra-login-secret'))!.value!
    databaseUrl: first(filter(portal.listSecrets().value, s => s.name == 'database-url'))!.value!
    modelApiKey: first(filter(worker.listSecrets().value, s => s.name == 'model-credential'))!.value!
    modelEndpoint: first(filter(currentWorker.env!, e => e.name == 'AZURE_OPENAI_ENDPOINT'))!.value!
    modelDeployment: first(filter(currentWorker.env!, e => e.name == 'AZURE_OPENAI_DEPLOYMENT'))!.value!
  }
}

output portalUrl string = apps.outputs.portalOrigin
