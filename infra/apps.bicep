targetScope = 'resourceGroup'

param location string = resourceGroup().location
param environmentName string
param portalName string
param workerName string
param webImage string
param backendImage string
param registryServer string
param registryPullIdentityId string
param modelEndpoint string
param modelDeployment string

@description('First release only. Create private, idle apps so their egress IPs can be allowlisted.')
param bootstrap bool = false

@secure()
param databaseUrl string

@secure()
param modelApiKey string

resource environment 'Microsoft.App/managedEnvironments@2025-01-01' existing = {
  name: environmentName
}

var pullIdentity = {
  type: 'UserAssigned'
  userAssignedIdentities: {
    '${registryPullIdentityId}': {}
  }
}
var registry = {
  server: registryServer
  identity: registryPullIdentityId
}
var databaseSecret = {
  name: 'database-url'
  value: databaseUrl
}
var databaseEnv = {
  name: 'DATABASE_URL'
  secretRef: 'database-url'
}
var idleCommand = ['sleep']
var idleArgs = ['infinity']

resource portal 'Microsoft.App/containerApps@2025-01-01' = {
  name: portalName
  location: location
  identity: pullIdentity
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: bootstrap ? null : {
        external: true
        allowInsecure: false
        targetPort: 3000
        transport: 'auto'
      }
      registries: [registry]
      identitySettings: [
        {
          identity: registryPullIdentityId
          lifecycle: 'None'
        }
      ]
      secrets: [databaseSecret]
    }
    template: {
      scale: {
        minReplicas: bootstrap ? 1 : 0
        maxReplicas: 1
      }
      containers: [
        {
          name: 'web'
          image: webImage
          command: bootstrap ? idleCommand : null
          args: bootstrap ? idleArgs : null
          env: [
            {
              name: 'API_UPSTREAM'
              value: 'http://127.0.0.1:8000'
            }
          ]
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
        }
        {
          name: 'api'
          image: backendImage
          command: bootstrap ? idleCommand : null
          args: bootstrap ? idleArgs : null
          env: [
            databaseEnv
            {
              name: 'PORTAL_ORIGIN'
              value: 'https://${portalName}.${environment.properties.defaultDomain}'
            }
            {
              name: 'PORTAL_SECURE_COOKIE'
              value: '1'
            }
          ]
          probes: bootstrap ? [] : [
            {
              type: 'Readiness'
              tcpSocket: {
                port: 8000
              }
              periodSeconds: 5
              timeoutSeconds: 2
              failureThreshold: 24
            }
          ]
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
        }
      ]
    }
  }
}

resource worker 'Microsoft.App/containerApps@2025-01-01' = {
  name: workerName
  location: location
  identity: pullIdentity
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: null
      registries: [registry]
      identitySettings: [
        {
          identity: registryPullIdentityId
          lifecycle: 'None'
        }
      ]
      secrets: [
        databaseSecret
        {
          name: 'model-credential'
          value: modelApiKey
        }
      ]
    }
    template: {
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
      containers: [
        {
          name: 'worker'
          image: backendImage
          command: bootstrap ? idleCommand : ['python']
          args: bootstrap ? idleArgs : [
            '-m'
            'fabrikam.worker'
          ]
          env: [
            databaseEnv
            {
              name: 'AZURE_OPENAI_ENDPOINT'
              value: modelEndpoint
            }
            {
              name: 'AZURE_OPENAI_DEPLOYMENT'
              value: modelDeployment
            }
            {
              name: 'AZURE_OPENAI_API_KEY'
              secretRef: 'model-credential'
            }
          ]
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
        }
      ]
    }
  }
}

output portalOrigin string = bootstrap ? '' : 'https://${portalName}.${environment.properties.defaultDomain}'
