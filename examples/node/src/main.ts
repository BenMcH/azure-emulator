/**
 * Cross-service Azure SDK example for the local azure-emulator:local image.
 *
 * Flow: store a signing secret in Key Vault, upload an order blob, enqueue a
 * work item, track status in Table Storage, store the order document in Cosmos
 * DB. The worker consumes the queue item, verifies the blob signature with the
 * Key Vault secret, and updates Table and Cosmos. Service Bus is covered by the
 * Python and .NET examples because the current emulator image does not grant
 * AMQP sender credit required by the Node SDK.
 *
 * Only loopback endpoints and disposable fake credentials are used. State lives
 * in the emulator process and is cleared when the container stops.
 */

import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { readFileSync } from "node:fs";
import https from "node:https";
import type { TokenCredential } from "@azure/core-auth";
import { ConnectionMode, CosmosClient } from "@azure/cosmos";
import {
  AzureNamedKeyCredential,
  TableClient,
} from "@azure/data-tables";
import { SecretClient } from "@azure/keyvault-secrets";
import {
  BlobServiceClient,
  StorageSharedKeyCredential,
  type ContainerClient,
} from "@azure/storage-blob";
import {
  QueueServiceClient,
  type QueueClient,
} from "@azure/storage-queue";

const ACCOUNT = "devstoreaccount1";
const STORAGE_KEY =
  "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/" +
  "K1SZFPTOtr/KBHBeksoGMGw==";
const COSMOS_KEY =
  "C2y6yDjf5/R+ob0N8A7Cgv30VRDJIWEHLM+4QDU5DE2nQ9nDuVTqobD4b8mGGyPMbIZ" +
  "nqyMsEcaGQy67XIw/Jw==";
function envUrl(name: string, fallback: string): string {
  return (process.env[name] ?? fallback).replace(/\/+$/, "");
}

function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(",")}]`;
  }
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).sort(
      ([left], [right]) => (left < right ? -1 : left > right ? 1 : 0),
    );
    return `{${entries
      .map(([key, entry]) => `${JSON.stringify(key)}:${canonicalJson(entry)}`)
      .join(",")}}`;
  }
  return JSON.stringify(value);
}

function sign(secret: string, payload: Buffer): string {
  return createHmac("sha256", secret).update(payload).digest("hex");
}

async function main(): Promise<void> {
  const runId = randomBytes(4).toString("hex");
  const orderId = `ord-${runId}`;
  const tenant = "north";
  const containerName = `orders-${runId}`;
  const blobName = `incoming/${orderId}.json`;
  const queueName = `orders-${runId}`;
  const tableName = `orders${runId}`;
  const cosmosDbName = `ordersdb-${runId}`;
  const cosmosContainerName = "orders";
  const secretName = `order-key-${runId}`;
  const secretValue = `local-signing-key-${runId}`;

  const blobEndpoint = envUrl(
    "BLOB_ENDPOINT",
    `http://127.0.0.1:10000/${ACCOUNT}`,
  );
  const queueEndpoint = envUrl(
    "QUEUE_ENDPOINT",
    `http://127.0.0.1:10001/${ACCOUNT}`,
  );
  const tableEndpoint = envUrl(
    "TABLE_ENDPOINT",
    `http://127.0.0.1:10002/${ACCOUNT}`,
  );
  const cosmosEndpoint = envUrl("COSMOS_ENDPOINT", "http://127.0.0.1:8081");
  const keyvaultUrl = envUrl("KEYVAULT_URL", "https://127.0.0.1:8443");
  const keyvaultCaCert = process.env.KEYVAULT_CA_CERT;
  if (!keyvaultCaCert && !process.env.NODE_EXTRA_CA_CERTS) {
    console.warn(
      "WARNING: KEYVAULT_CA_CERT is not set; Node must trust the local " +
        "Key Vault certificate via NODE_EXTRA_CA_CERTS.",
    );
  }

  const blobService = new BlobServiceClient(
    blobEndpoint,
    new StorageSharedKeyCredential(ACCOUNT, STORAGE_KEY),
  );
  const queueService = new QueueServiceClient(
    queueEndpoint,
    new StorageSharedKeyCredential(ACCOUNT, STORAGE_KEY),
  );
  const tableClient = new TableClient(
    tableEndpoint,
    tableName,
    new AzureNamedKeyCredential(ACCOUNT, STORAGE_KEY),
    { allowInsecureConnection: true },
  );
  const cosmosClient = new CosmosClient({
    endpoint: cosmosEndpoint,
    key: COSMOS_KEY,
    connectionPolicy: { connectionMode: ConnectionMode.Gateway },
  });
  const localCredential: TokenCredential = {
    getToken: async () => ({
      token: "emulator-token",
      expiresOnTimestamp: Date.now() + 3_600_000,
    }),
  };
  const keyvaultClient = new SecretClient(keyvaultUrl, localCredential, {
    agent: keyvaultCaCert
      ? new https.Agent({ ca: readFileSync(keyvaultCaCert, "utf8") })
      : undefined,
    // The emulator's 401 challenge uses a loopback resource suffix that the
    // Node SDK's strict domain check rejects. Safe for this local-only example.
    disableChallengeResourceVerification: true,
  });

  let blobContainer: ContainerClient | undefined;
  let queueClient: QueueClient | undefined;
  let tableCreated = false;
  let cosmosCreated = false;
  let secretCreated = false;

  try {
    console.log(`[node] run ${runId}: creating local resources`);
    const secret = await keyvaultClient.setSecret(secretName, secretValue, {
      tags: { run: runId, env: "examples" },
    });
    secretCreated = true;
    const secretVersion = secret.properties.version ?? "";

    blobContainer = blobService.getContainerClient(containerName);
    await blobContainer.create({ metadata: { run: runId } });

    queueClient = queueService.getQueueClient(queueName);
    await queueClient.create({ metadata: { run: runId } });

    await tableClient.createTable();
    tableCreated = true;

    const { database } = await cosmosClient.databases.createIfNotExists({
      id: cosmosDbName,
    });
    cosmosCreated = true;
    const { container: cosmosContainer } =
      await database.containers.createIfNotExists({
        id: cosmosContainerName,
        partitionKey: { paths: ["/tenant"] },
      });

    console.log(
      "[node] producer: signing, uploading, enqueueing, storing",
    );
    const fetchedSecret = await keyvaultClient.getSecret(secretName);
    if (fetchedSecret.value !== secretValue) {
      throw new Error("Key Vault secret value did not round-trip");
    }

    const order = {
      id: orderId,
      tenant,
      amount: 42.5,
      currency: "USD",
      items: [{ sku: "book", qty: 1 }],
      status: "created",
    };
    const payload = Buffer.from(canonicalJson(order), "utf8");
    const signature = sign(fetchedSecret.value, payload);

    const blockBlobClient = blobContainer.getBlockBlobClient(blobName);
    await blockBlobClient.uploadData(payload, {
      metadata: { orderid: orderId, signature },
      blobHTTPHeaders: { blobContentType: "application/json" },
    });
    const blobProperties = await blockBlobClient.getProperties();
    if (blobProperties.metadata?.signature !== signature) {
      throw new Error("Blob metadata signature was not stored");
    }

    await queueClient.sendMessage(
      JSON.stringify({ orderId, blobName, signature }),
    );

    await tableClient.createEntity({
      partitionKey: "order",
      rowKey: orderId,
      status: "created",
      tenant,
      amount: 42.5,
      blobName,
      signature,
      secretVersion,
    });

    await cosmosContainer.items.upsert({
      id: orderId,
      tenant,
      status: "created",
      amount: 42.5,
      currency: "USD",
      blobName,
      signature,
      secretVersion,
      items: order.items,
    });

    console.log("[node] worker: consuming storage queue work item");
    console.log("[node] worker: receiving storage queue message");
    const receiveResponse = await queueClient.receiveMessages({
      numberOfMessages: 1,
      visibilityTimeout: 30,
    });
    const received = receiveResponse.receivedMessageItems[0];
    if (!received) throw new Error("queue message was not delivered");
    console.log("[node] worker: downloading and verifying blob");
    const envelope = JSON.parse(received.messageText) as {
      orderId: string;
      blobName: string;
      signature: string;
    };
    if (envelope.orderId !== orderId) {
      throw new Error("queue message referenced the wrong order");
    }

    const downloaded = await blobContainer
      .getBlockBlobClient(envelope.blobName)
      .downloadToBuffer();
    const signingSecret = await keyvaultClient.getSecret(secretName);
    if (!signingSecret.value) throw new Error("Key Vault secret was empty");
    const expectedSignature = sign(signingSecret.value, downloaded);
    const matches =
      expectedSignature.length === envelope.signature.length &&
      timingSafeEqual(
        Buffer.from(expectedSignature, "utf8"),
        Buffer.from(envelope.signature, "utf8"),
      );
    if (!matches) {
      throw new Error("blob signature did not match Key Vault signing key");
    }
    const parsedOrder = JSON.parse(downloaded.toString("utf8")) as typeof order;
    if (parsedOrder.id !== orderId) {
      throw new Error("blob payload contained the wrong order id");
    }

    const processedAt = new Date().toISOString();
    console.log("[node] worker: updating table and cosmos");
    await tableClient.upsertEntity(
      {
        partitionKey: "order",
        rowKey: orderId,
        status: "processed",
        processedAt,
      },
      "Merge",
    );
    await cosmosContainer.items.upsert({
      id: orderId,
      tenant,
      status: "processed",
      amount: parsedOrder.amount,
      currency: parsedOrder.currency,
      blobName,
      signature,
      secretVersion,
      processedAt,
      items: parsedOrder.items,
    });

    console.log("[node] worker: deleting storage queue message");
    await queueClient.deleteMessage(received.messageId, received.popReceipt);

    console.log("[node] verifying cross-service state and cleanup");
    const downloadedAgain = await blobContainer
      .getBlockBlobClient(blobName)
      .downloadToBuffer();
    if (!downloadedAgain.equals(payload)) {
      throw new Error("blob payload changed unexpectedly");
    }
    const remaining = await queueClient.receiveMessages({
      numberOfMessages: 1,
      visibilityTimeout: 1,
    });
    if (remaining.receivedMessageItems.length !== 0) {
      throw new Error("queue should be empty after processing");
    }

    const tableEntity = (await tableClient.getEntity(
      "order",
      orderId,
    )) as Record<string, unknown>;
    if (
      tableEntity.status !== "processed" ||
      tableEntity.signature !== signature
    ) {
      throw new Error("Table entity was not updated as expected");
    }
    const tableRows: Record<string, unknown>[] = [];
    for await (const row of tableClient.listEntities({
      queryOptions: {
        filter: `PartitionKey eq 'order' and RowKey eq '${orderId}'`,
      },
    })) {
      tableRows.push(row as Record<string, unknown>);
    }
    if (tableRows.length !== 1 || tableRows[0].status !== "processed") {
      throw new Error("Table query did not return the processed order");
    }

    const itemResponse = await cosmosContainer
      .item(orderId, tenant)
      .read();
    const storedDoc = itemResponse.resource as Record<string, unknown>;
    if (storedDoc.status !== "processed") {
      throw new Error("Cosmos item was not updated as expected");
    }
    const queryResponse = await cosmosContainer.items
      .query({
        query:
          "SELECT * FROM c WHERE c.tenant = @tenant AND c.status = @status",
        parameters: [
          { name: "@tenant", value: tenant },
          { name: "@status", value: "processed" },
        ],
      })
      .fetchAll();
    const queryRows = queryResponse.resources as Record<string, unknown>[];
    if (queryRows.length !== 1 || queryRows[0].id !== orderId) {
      throw new Error("Cosmos query did not return the processed order");
    }

    const finalSecret = await keyvaultClient.getSecret(secretName);
    if (
      finalSecret.value !== secretValue ||
      finalSecret.properties.version !== secretVersion
    ) {
      throw new Error("Key Vault secret verification failed");
    }

    console.log(
      `[node] OK order=${orderId} blob=${blobName} ` +
        `table=${tableName} cosmos=${cosmosDbName}`,
    );
  } finally {
    console.log("[node] cleanup: deleting local resources");
    const cleanupErrors: string[] = [];
    if (blobContainer) {
      try {
        await blobContainer.delete();
      } catch (error) {
        cleanupErrors.push(`blob container: ${String(error)}`);
      }
    }
    if (queueClient) {
      try {
        await queueClient.delete();
      } catch (error) {
        cleanupErrors.push(`queue: ${String(error)}`);
      }
    }
    if (tableCreated) {
      try {
        await tableClient.deleteTable();
      } catch (error) {
        cleanupErrors.push(`table: ${String(error)}`);
      }
    }
    if (cosmosCreated) {
      try {
        await cosmosClient.database(cosmosDbName).delete();
      } catch (error) {
        cleanupErrors.push(`cosmos database: ${String(error)}`);
      }
    }
    if (secretCreated) {
      try {
        const deletePoller =
          await keyvaultClient.beginDeleteSecret(secretName);
        await deletePoller.pollUntilDone();
        await keyvaultClient.purgeDeletedSecret(secretName);
      } catch (error) {
        cleanupErrors.push(`key vault secret: ${String(error)}`);
      }
    }
    if (cleanupErrors.length > 0) {
      console.warn("[node] cleanup warnings:");
      for (const error of cleanupErrors) {
        console.warn(`  - ${error}`);
      }
    } else {
      console.log("[node] cleanup complete");
    }
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
