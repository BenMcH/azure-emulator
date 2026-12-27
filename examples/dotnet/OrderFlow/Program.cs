// Cross-service Azure SDK example for the local azure-emulator:local image.
//
// Flow: store a signing secret in Key Vault, upload an order blob, enqueue a
// work item, track status in Table Storage, store the order document in Cosmos
// DB. The worker consumes the queue item, verifies the blob signature with the
// Key Vault secret, and updates Table and Cosmos. Service Bus is covered by the
// Python example because the current emulator image only accepts the SASL
// ANONYMOUS mechanism used by the Python SDK.
//
// Only loopback endpoints and disposable fake credentials are used. State lives
// in the emulator process and is cleared when the container stops.

using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Azure;
using Azure.Core;
using Azure.Core.Pipeline;
using Azure.Data.Tables;
using Azure.Security.KeyVault.Secrets;
using Azure.Storage;
using Azure.Storage.Blobs;
using Azure.Storage.Blobs.Models;
using Azure.Storage.Queues;
using Microsoft.Azure.Cosmos;

const string Account = "devstoreaccount1";
const string StorageKey =
    "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/" +
    "K1SZFPTOtr/KBHBeksoGMGw==";
const string CosmosKey =
    "C2y6yDjf5/R+ob0N8A7Cgv30VRDJIWEHLM+4QDU5DE2nQ9nDuVTqobD4b8mGGyPMbIZ" +
    "nqyMsEcaGQy67XIw/Jw==";

static string EnvUrl(string name, string fallback) =>
    (Environment.GetEnvironmentVariable(name) ?? fallback).TrimEnd('/');

static string Sign(string secret, byte[] payload) =>
    Convert.ToHexString(
            HMACSHA256.HashData(Encoding.UTF8.GetBytes(secret), payload))
        .ToLowerInvariant();

var runId = Guid.NewGuid().ToString("N")[..8];
var orderId = $"ord-{runId}";
const string tenant = "north";
var containerName = $"orders-{runId}";
var blobName = $"incoming/{orderId}.json";
var queueName = $"orders-{runId}";
var tableName = $"orders{runId}";
var cosmosDbName = $"ordersdb-{runId}";
const string cosmosContainerName = "orders";
var secretName = $"order-key-{runId}";
var secretValue = $"local-signing-key-{runId}";

var blobEndpoint = EnvUrl("BLOB_ENDPOINT", $"http://127.0.0.1:10000/{Account}");
var queueEndpoint = EnvUrl("QUEUE_ENDPOINT", $"http://127.0.0.1:10001/{Account}");
var tableEndpoint = EnvUrl("TABLE_ENDPOINT", $"http://127.0.0.1:10002/{Account}");
var cosmosEndpoint = EnvUrl("COSMOS_ENDPOINT", "http://127.0.0.1:8081");
var keyvaultUrl = EnvUrl("KEYVAULT_URL", "https://127.0.0.1:8443");
var keyvaultCaCert = Environment.GetEnvironmentVariable("KEYVAULT_CA_CERT");

var blobService = new BlobServiceClient(
    new Uri(blobEndpoint),
    new StorageSharedKeyCredential(Account, StorageKey));
var queueService = new QueueServiceClient(
    new Uri(queueEndpoint),
    new StorageSharedKeyCredential(Account, StorageKey));
var tableService = new TableServiceClient(
    new Uri(tableEndpoint),
    new TableSharedKeyCredential(Account, StorageKey));
var cosmosOptions = new CosmosClientOptions
{
    ConnectionMode = ConnectionMode.Gateway,
    LimitToEndpoint = true,
    // Avoid session-token lookups against the emulator's simplified resource ids.
    ConsistencyLevel = ConsistencyLevel.Eventual,
    UseSystemTextJsonSerializerWithOptions =
        new JsonSerializerOptions(JsonSerializerDefaults.Web),
    // The emulator echoes x-ms-activity-id when provided and otherwise returns
    // a numeric sequence that the .NET SDK rejects as a non-GUID.
    HttpClientFactory = () => new HttpClient(new LocalActivityIdHandler()),
};
var cosmosClient = new CosmosClient(cosmosEndpoint, CosmosKey, cosmosOptions);

var keyvaultHandler = new HttpClientHandler();
if (!string.IsNullOrEmpty(keyvaultCaCert))
{
    var localCert = X509Certificate2.CreateFromPem(File.ReadAllText(keyvaultCaCert));
    keyvaultHandler.ServerCertificateCustomValidationCallback =
        (_, serverCert, _, _) =>
            serverCert is not null &&
            serverCert.Thumbprint == localCert.Thumbprint;
}
else
{
    Console.WriteLine(
        "WARNING: KEYVAULT_CA_CERT is not set; disabling local TLS " +
        "verification for the Key Vault emulator.");
    keyvaultHandler.ServerCertificateCustomValidationCallback =
        HttpClientHandler.DangerousAcceptAnyServerCertificateValidator;
}

var keyvaultOptions = new SecretClientOptions
{
    Transport = new HttpClientTransport(new HttpClient(keyvaultHandler)),
    // The emulator's loopback challenge suffix is rejected by the SDK's strict
    // vault-domain check. Safe to disable for this local-only example.
    DisableChallengeResourceVerification = true,
};
var keyvaultClient = new SecretClient(
    new Uri(keyvaultUrl),
    new LocalTokenCredential(),
    keyvaultOptions);

BlobContainerClient? blobContainer = null;
QueueClient? queueClient = null;
var tableCreated = false;
var cosmosCreated = false;
var secretCreated = false;

try
{
    Console.WriteLine($"[dotnet] run {runId}: creating local resources");
    var secret = await keyvaultClient.SetSecretAsync(secretName, secretValue);
    secretCreated = true;
    var secretVersion = secret.Value.Properties.Version;

    blobContainer = await blobService.CreateBlobContainerAsync(
        containerName,
        metadata: new Dictionary<string, string> { ["run"] = runId });

    queueClient = queueService.GetQueueClient(queueName);
    await queueClient.CreateAsync(new Dictionary<string, string> { ["run"] = runId });

    var tableClient = tableService.GetTableClient(tableName);
    await tableClient.CreateAsync();
    tableCreated = true;

    var database = (await cosmosClient.CreateDatabaseIfNotExistsAsync(cosmosDbName)).Database;
    cosmosCreated = true;
    var cosmosContainer = (await database.CreateContainerIfNotExistsAsync(
        cosmosContainerName,
        partitionKeyPath: "/tenant")).Container;

    Console.WriteLine("[dotnet] producer: signing, uploading, enqueueing, storing");
    var fetchedSecret = await keyvaultClient.GetSecretAsync(secretName);
    if (fetchedSecret.Value.Value != secretValue)
    {
        throw new InvalidOperationException("Key Vault secret value did not round-trip");
    }

    var order = new Order(
        orderId,
        tenant,
        42.5,
        "USD",
        [new OrderItem("book", 1)],
        "created");
    var payload = JsonSerializer.SerializeToUtf8Bytes(order);
    var signature = Sign(fetchedSecret.Value.Value, payload);

    var blobClient = blobContainer.GetBlobClient(blobName);
    await blobClient.UploadAsync(
        BinaryData.FromBytes(payload),
        new BlobUploadOptions
        {
            Metadata = new Dictionary<string, string>
            {
                ["orderid"] = orderId,
                ["signature"] = signature,
            },
            HttpHeaders = new BlobHttpHeaders { ContentType = "application/json" },
        });
    var blobProperties = (await blobClient.GetPropertiesAsync()).Value;
    if (blobProperties.Metadata["signature"] != signature)
    {
        throw new InvalidOperationException("Blob metadata signature was not stored");
    }

    var envelope = new QueueEnvelope(orderId, blobName, signature);
    await queueClient.SendMessageAsync(JsonSerializer.Serialize(envelope));

    var createdEntity = new TableEntity("order", orderId)
    {
        ["Status"] = "created",
        ["Tenant"] = tenant,
        ["Amount"] = "42.5",
        ["BlobName"] = blobName,
        ["Signature"] = signature,
        ["SecretVersion"] = secretVersion,
    };
    await tableClient.AddEntityAsync(createdEntity);

    var document = new OrderDocument
    {
        Id = orderId,
        Tenant = tenant,
        Status = "created",
        Amount = 42.5,
        Currency = "USD",
        BlobName = blobName,
        Signature = signature,
        SecretVersion = secretVersion,
        Items = order.Items,
    };
    await cosmosContainer.UpsertItemAsync(document, new PartitionKey(tenant));

    Console.WriteLine("[dotnet] worker: consuming storage queue work item");
    var received = (await queueClient.ReceiveMessageAsync(
        visibilityTimeout: TimeSpan.FromSeconds(30))).Value;
    if (received is null)
    {
        throw new InvalidOperationException("queue message was not delivered");
    }
    var receivedEnvelope = JsonSerializer.Deserialize<QueueEnvelope>(received.MessageText);
    if (receivedEnvelope.OrderId != orderId)
    {
        throw new InvalidOperationException("queue message referenced the wrong order");
    }

    var downloadedBlob = await blobContainer.GetBlobClient(receivedEnvelope.BlobName)
        .DownloadContentAsync();
    var downloaded = downloadedBlob.Value.Content.ToArray();
    var signingSecret = (await keyvaultClient.GetSecretAsync(secretName)).Value.Value;
    var expectedSignature = Sign(signingSecret, downloaded);
    var signatureMatches = CryptographicOperations.FixedTimeEquals(
        Encoding.UTF8.GetBytes(expectedSignature),
        Encoding.UTF8.GetBytes(receivedEnvelope.Signature));
    if (!signatureMatches)
    {
        throw new InvalidOperationException(
            "blob signature did not match Key Vault signing key");
    }
    var parsedOrder = JsonSerializer.Deserialize<Order>(downloaded);
    if (parsedOrder.Id != orderId)
    {
        throw new InvalidOperationException("blob payload contained the wrong order id");
    }

    var processedAt = DateTimeOffset.UtcNow.ToString("O");
    await tableClient.UpsertEntityAsync(
        new TableEntity("order", orderId)
        {
            ["Status"] = "processed",
            ["ProcessedAt"] = processedAt,
        },
        TableUpdateMode.Merge);

    document.Status = "processed";
    document.ProcessedAt = processedAt;
    await cosmosContainer.UpsertItemAsync(document, new PartitionKey(tenant));

    await queueClient.DeleteMessageAsync(received.MessageId, received.PopReceipt);

    Console.WriteLine("[dotnet] verifying cross-service state and cleanup");
    var downloadedAgain = await blobContainer.GetBlobClient(blobName)
        .DownloadContentAsync();
    if (!downloadedAgain.Value.Content.ToArray().AsSpan().SequenceEqual(payload))
    {
        throw new InvalidOperationException("blob payload changed unexpectedly");
    }
    var remaining = (await queueClient.ReceiveMessageAsync()).Value;
    if (remaining is not null)
    {
        throw new InvalidOperationException("queue should be empty after processing");
    }

    var tableEntity = (await tableClient.GetEntityAsync<TableEntity>("order", orderId)).Value;
    if (tableEntity["Status"]?.ToString() != "processed" ||
        tableEntity["Signature"]?.ToString() != signature)
    {
        throw new InvalidOperationException("Table entity was not updated as expected");
    }
    var tableRows = new List<TableEntity>();
    await foreach (var row in tableClient.QueryAsync<TableEntity>(
        $"PartitionKey eq 'order' and RowKey eq '{orderId}'"))
    {
        tableRows.Add(row);
    }
    if (tableRows.Count != 1 || tableRows[0]["Status"]?.ToString() != "processed")
    {
        throw new InvalidOperationException("Table query did not return the processed order");
    }

    var storedDoc = (await cosmosContainer.ReadItemAsync<OrderDocument>(
        orderId,
        new PartitionKey(tenant))).Resource;
    if (storedDoc.Status != "processed" ||
        storedDoc.Items.Length != 1 ||
        storedDoc.Items[0].Sku != "book")
    {
        throw new InvalidOperationException("Cosmos item was not updated as expected");
    }
    var finalSecret = (await keyvaultClient.GetSecretAsync(secretName)).Value;
    if (finalSecret.Value != secretValue ||
        finalSecret.Properties.Version != secretVersion)
    {
        throw new InvalidOperationException("Key Vault secret verification failed");
    }

    Console.WriteLine(
        $"[dotnet] OK order={orderId} blob={blobName} table={tableName} " +
        $"cosmos={cosmosDbName}");
}
finally
{
    Console.WriteLine("[dotnet] cleanup: deleting local resources");
    var cleanupErrors = new List<string>();
    if (blobContainer is not null)
    {
        try
        {
            await blobContainer.DeleteIfExistsAsync();
        }
        catch (Exception error)
        {
            cleanupErrors.Add($"blob container: {error.Message}");
        }
    }
    if (queueClient is not null)
    {
        try
        {
            await queueClient.DeleteIfExistsAsync();
        }
        catch (Exception error)
        {
            cleanupErrors.Add($"queue: {error.Message}");
        }
    }
    if (tableCreated)
    {
        try
        {
            await tableService.DeleteTableAsync(tableName);
        }
        catch (Exception error)
        {
            cleanupErrors.Add($"table: {error.Message}");
        }
    }
    if (cosmosCreated)
    {
        try
        {
            await cosmosClient.GetDatabase(cosmosDbName).DeleteAsync();
        }
        catch (Exception error)
        {
            cleanupErrors.Add($"cosmos database: {error.Message}");
        }
    }
    if (secretCreated)
    {
        try
        {
            var deleteOperation =
                await keyvaultClient.StartDeleteSecretAsync(secretName);
            await deleteOperation.WaitForCompletionAsync();
            await keyvaultClient.PurgeDeletedSecretAsync(secretName);
        }
        catch (Exception error)
        {
            cleanupErrors.Add($"key vault secret: {error.Message}");
        }
    }
    cosmosClient.Dispose();
    if (cleanupErrors.Count > 0)
    {
        Console.WriteLine("[dotnet] cleanup warnings:");
        foreach (var error in cleanupErrors)
        {
            Console.WriteLine($"  - {error}");
        }
    }
    else
    {
        Console.WriteLine("[dotnet] cleanup complete");
    }
}

sealed class LocalActivityIdHandler : DelegatingHandler
{
    public LocalActivityIdHandler()
        : base(new HttpClientHandler())
    {
    }

    protected override Task<HttpResponseMessage> SendAsync(
        HttpRequestMessage request,
        CancellationToken cancellationToken)
    {
        request.Headers.Remove("x-ms-activity-id");
        request.Headers.TryAddWithoutValidation(
            "x-ms-activity-id",
            Guid.NewGuid().ToString());
        return base.SendAsync(request, cancellationToken);
    }
}

sealed class LocalTokenCredential : TokenCredential
{
    public override AccessToken GetToken(
        TokenRequestContext requestContext,
        CancellationToken cancellationToken = default) =>
        new("emulator-token", DateTimeOffset.UtcNow.AddHours(1));

    public override ValueTask<AccessToken> GetTokenAsync(
        TokenRequestContext requestContext,
        CancellationToken cancellationToken = default) =>
        ValueTask.FromResult(GetToken(requestContext, cancellationToken));
}

readonly record struct OrderItem(
    [property: JsonPropertyName("sku")] string Sku,
    [property: JsonPropertyName("qty")] int Qty);

readonly record struct Order(
    [property: JsonPropertyName("id")] string Id,
    [property: JsonPropertyName("tenant")] string Tenant,
    [property: JsonPropertyName("amount")] double Amount,
    [property: JsonPropertyName("currency")] string Currency,
    [property: JsonPropertyName("items")] OrderItem[] Items,
    [property: JsonPropertyName("status")] string Status);

readonly record struct QueueEnvelope(
    [property: JsonPropertyName("orderId")] string OrderId,
    [property: JsonPropertyName("blobName")] string BlobName,
    [property: JsonPropertyName("signature")] string Signature);

readonly record struct OrderEvent(
    [property: JsonPropertyName("orderId")] string OrderId,
    [property: JsonPropertyName("event")] string Event,
    [property: JsonPropertyName("tenant")] string Tenant);

sealed class OrderDocument
{
    [JsonPropertyName("id")]
    public string Id { get; set; } = "";

    [JsonPropertyName("tenant")]
    public string Tenant { get; set; } = "";

    [JsonPropertyName("status")]
    public string Status { get; set; } = "";

    [JsonPropertyName("amount")]
    public double Amount { get; set; }

    [JsonPropertyName("currency")]
    public string Currency { get; set; } = "";

    [JsonPropertyName("blobName")]
    public string BlobName { get; set; } = "";

    [JsonPropertyName("signature")]
    public string Signature { get; set; } = "";

    [JsonPropertyName("secretVersion")]
    public string SecretVersion { get; set; } = "";

    [JsonPropertyName("processedAt")]
    public string? ProcessedAt { get; set; }

    [JsonPropertyName("items")]
    public OrderItem[] Items { get; set; } = [];
}
