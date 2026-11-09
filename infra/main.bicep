targetScope = 'resourceGroup'

param location string = resourceGroup().location
param containerAppName string = 'ai-support-copilot'
param containerImage string
param registryServer string
param registryUsername string
@secure()
param registryPassword string
@secure()
param openAiApiKey string = ''
@secure()
param apiAuthToken string
param openAiModel string = 'gpt-4.1-mini'
param cosmosAccountName string = 'aisupport-${uniqueString(resourceGroup().id)}'

resource cosmosAccount 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' = {
  name: cosmosAccountName
  location: location
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    locations: [
      {
        locationName: location
        failoverPriority: 0
        isZoneRedundant: false
      }
    ]
    consistencyPolicy: {
      defaultConsistencyLevel: 'Session'
    }
    capabilities: [
      {
        name: 'EnableServerless'
      }
    ]
  }
}

resource cosmosDatabase 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-05-15' = {
  parent: cosmosAccount
  name: 'ai-support-copilot'
  properties: {
    resource: {
      id: 'ai-support-copilot'
    }
  }
}

resource cosmosContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = {
  parent: cosmosDatabase
  name: 'incidents'
  properties: {
    resource: {
      id: 'incidents'
      partitionKey: {
        paths: [
          '/request_id'
        ]
        kind: 'Hash'
      }
      defaultTtl: 2592000
    }
  }
}

resource containerAppsEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${containerAppName}-environment'
  location: location
  properties: {}
}

var cosmosKey = cosmosAccount.listKeys().primaryMasterKey

resource containerApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: containerAppName
  location: location
  dependsOn: [
    cosmosContainer
  ]
  properties: {
    managedEnvironmentId: containerAppsEnvironment.id
    configuration: {
      registries: [
        {
          server: registryServer
          username: registryUsername
          passwordSecretRef: 'registry-password'
        }
      ]
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
      }
      secrets: [
        {
          name: 'registry-password'
          value: registryPassword
        }
        {
          name: 'openai-api-key'
          value: openAiApiKey
        }
        {
          name: 'api-auth-token'
          value: apiAuthToken
        }
        {
          name: 'cosmos-key'
          value: cosmosKey
        }
      ]
    }
    template: {
      containers: [
        {
          name: containerAppName
          image: containerImage
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: [
            {
              name: 'OPENAI_API_KEY'
              secretRef: 'openai-api-key'
            }
            {
              name: 'OPENAI_MODEL'
              value: openAiModel
            }
            {
              name: 'API_AUTH_TOKEN'
              secretRef: 'api-auth-token'
            }
            {
              name: 'RATE_LIMIT_REQUESTS'
              value: '10'
            }
            {
              name: 'RATE_LIMIT_WINDOW_SECONDS'
              value: '60'
            }
            {
              name: 'COSMOS_ENDPOINT'
              value: cosmosAccount.properties.documentEndpoint
            }
            {
              name: 'COSMOS_KEY'
              secretRef: 'cosmos-key'
            }
            {
              name: 'COSMOS_DATABASE'
              value: 'ai-support-copilot'
            }
            {
              name: 'COSMOS_CONTAINER'
              value: 'incidents'
            }
          ]
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 3
      }
    }
  }
}

output containerAppUrl string = 'https://${containerApp.properties.configuration.ingress.fqdn}'
