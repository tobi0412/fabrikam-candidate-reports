targetScope = 'resourceGroup'

resource portal 'Microsoft.App/containerApps@2025-01-01' existing = {
  name: 'fabrikam-portal'
}
resource worker 'Microsoft.App/containerApps@2025-01-01' existing = {
  name: 'fabrikam-worker'
}

module rules 'postgres-egress-rules.bicep' = {
  name: 'fabrikam-postgres-egress'
  params: {
    serverName: 'fabrikam-pg-53a91264'
    portalAddresses: portal.properties.outboundIpAddresses!
    workerAddresses: worker.properties.outboundIpAddresses!
  }
}
