param serverName string
@minLength(1)
param portalAddresses string[]
@minLength(1)
param workerAddresses string[]

var addresses = union(portalAddresses, workerAddresses)
resource server 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' existing = {
  name: serverName
}

resource rules 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = [for ip in addresses: if (ip != '0.0.0.0') {
  parent: server
  name: 'aca-${replace(ip, '.', '-')}'
  properties: {
    startIpAddress: ip
    endIpAddress: ip
  }
}]
