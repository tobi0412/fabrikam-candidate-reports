// Read the installed gateway configuration before exposing the portal's trusted-header proxy.
param portalName string
param clientId string
param issuer string

resource existingPortal 'Microsoft.App/containerApps@2025-01-01' existing = {
  name: portalName
}
resource auth 'Microsoft.App/containerApps/authConfigs@2025-01-01' existing = {
  parent: existingPortal
  name: 'current'
}

var aad = auth.properties.?identityProviders.?azureActiveDirectory
var requirements = [
  auth.properties.?platform.?enabled == true
  auth.properties.?globalValidation.?unauthenticatedClientAction == 'RedirectToLoginPage'
  empty(auth.properties.?globalValidation.?excludedPaths)
  aad.?enabled == true
  aad.?registration.?clientId == clientId
  aad.?registration.?openIdIssuer == issuer
  aad.?registration.?clientSecretSettingName == 'entra-login-secret'
  aad.?validation.?allowedAudiences == [clientId]
]
output ready bool = !contains(requirements, false)
