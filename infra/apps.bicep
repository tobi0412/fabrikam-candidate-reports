targetScope = 'resourceGroup'

param location string = resourceGroup().location
param environmentName string
param entraClientId string
@secure()
param entraClientSecret string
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
param passwordLogin bool = false
param privatePortal bool = false

@secure()
param databaseUrl string

@secure()
param modelApiKey string

resource appEnvironment 'Microsoft.App/managedEnvironments@2025-01-01' existing = {
  name: environmentName
}

var issuer = uri(environment().authentication.loginEndpoint, '/${tenant().tenantId}/v2.0')
module authCheck 'portal-auth-ready.bicep' = if (!bootstrap && !passwordLogin) {
  name: 'auth-${uniqueString(deployment().name, portalName)}'
  params: {
    portalName: portalName
    clientId: entraClientId
    issuer: issuer
  }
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
var authMode = {
  name: 'PORTAL_AUTH_MODE'
  value: passwordLogin ? 'local' : 'entra'
}
var idleCommand = ['sleep']
var idleArgs = ['infinity']

resource portal 'Microsoft.App/containerApps@2025-01-01' = {
  name: portalName
  location: location
  identity: pullIdentity
  properties: {
    environmentId: appEnvironment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: !bootstrap && !privatePortal && (passwordLogin || authCheck!.outputs.ready)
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
      secrets: [
        databaseSecret
        {
          name: 'entra-login-secret'
          value: entraClientSecret
        }
      ]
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
          env: [
            authMode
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
          command: bootstrap ? idleCommand : ['uvicorn']
          args: bootstrap ? idleArgs : ['fabrikam.api.app:app', '--host', '127.0.0.1', '--port', '8000', '--no-access-log']
          env: [
            authMode
            {
              name: 'PORTAL_ENTRA_TENANT_ID'
              value: tenant().tenantId
            }
            databaseEnv
            {
              name: 'PORTAL_ORIGIN'
              value: 'https://${portalName}.${appEnvironment.properties.defaultDomain}'
            }
            {
              name: 'PORTAL_SECURE_COOKIE'
              value: '1'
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

resource portalAuth 'Microsoft.App/containerApps/authConfigs@2025-01-01' = {
  parent: portal
  name: 'current'
  properties: {
    platform: {
      enabled: !passwordLogin
    }
    globalValidation: {
      unauthenticatedClientAction: 'RedirectToLoginPage'
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: !passwordLogin
        registration: {
          clientId: entraClientId
          clientSecretSettingName: 'entra-login-secret'
          openIdIssuer: issuer
        }
        validation: {
          allowedAudiences: [entraClientId]
        }
      }
    }
  }
}

resource worker 'Microsoft.App/containerApps@2025-01-01' = {
  name: workerName
  location: location
  identity: pullIdentity
  properties: {
    environmentId: appEnvironment.id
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
          command: ['/bin/sh', '-c']
          args: [
            bootstrap ? 'exec sleep infinity' : 'if [ "$AZURE_OPENAI_API_KEY" = pending-operator-configuration ]; then exec sleep infinity; fi; exec python -m fabrikam.worker'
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

output portalOrigin string = (bootstrap || privatePortal) ? '' : ((passwordLogin || authCheck!.outputs.ready)
  ? 'https://${portalName}.${appEnvironment.properties.defaultDomain}'
  : fail('The portal was kept private while its Entra settings were reapplied. Verify the registration and assigned roles, then rerun the deployment.'))
