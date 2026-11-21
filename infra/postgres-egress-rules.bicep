param serverName string
@minLength(1)
param portalAddresses string[]
@minLength(1)
param workerAddresses string[]

var reported = union(portalAddresses, workerAddresses)
var addresses = contains(reported, '0.0.0.0')
  ? fail('Expected explicit Container App outbound IPv4 addresses.')
  : reported
resource server 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' existing = {
  name: serverName
}

resource rules 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = [for ip in addresses: {
  parent: server
  name: 'aca-${replace(ip, '.', '-')}'
  properties: {
    startIpAddress: ip
    endIpAddress: ip
  }
}]
