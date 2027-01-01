/**
 * The README program with the installed LlamaIndex packages: index one document, ask one question.
 * A loopback server is the OpenAI API and receives the traces. No credentials, no other network.
 */
import { createServer, Server } from "http";
import { AddressInfo } from "net";
import { register, ProjectType } from "@traceai/fi-core";
import { OpenAI, OpenAIEmbedding } from "@llamaindex/openai";
import * as LlamaIndex from "llamaindex";
import { LlamaIndexInstrumentation } from "../index";

const TEXT = "LlamaIndex is a data framework.";
const QUESTION = "What is LlamaIndex?";
const ANSWER = "A data framework.";
const FI_ENV = { FI_API_KEY: "placeholder", FI_SECRET_KEY: "placeholder", FI_BASE_URL: "" };

interface WireSpan {
  name: string;
  traceId: string;
  status?: { code?: number };
  attributes: { key: string; value: Record<string, unknown> }[];
}

function openAIReply(url: string, body: { model: string; input?: string | string[]; encoding_format?: string }) {
  if (url.endsWith("/embeddings")) {
    const vector = new Float32Array(1536).fill(0.1);
    const embedding =
      body.encoding_format === "base64" ? Buffer.from(vector.buffer).toString("base64") : Array.from(vector);
    const inputs = ([] as string[]).concat(body.input ?? []);
    return {
      object: "list",
      model: body.model,
      data: inputs.map((_, index) => ({ object: "embedding", index, embedding })),
      usage: { prompt_tokens: 3, total_tokens: 3 },
    };
  }
  return {
    id: "c1",
    object: "chat.completion",
    created: 1,
    model: body.model,
    choices: [{ index: 0, finish_reason: "stop", message: { role: "assistant", content: ANSWER } }],
    usage: { prompt_tokens: 11, completion_tokens: 7, total_tokens: 18 },
  };
}

const attributes = (span: WireSpan) =>
  Object.fromEntries(span.attributes.map(({ key, value }) => [key, Object.values(value)[0]]));

describe("installed LlamaIndex packages", () => {
  let server: Server;
  const spans: WireSpan[] = [];
  const saved = Object.fromEntries(Object.keys(FI_ENV).map((name) => [name, process.env[name]]));

  beforeAll(async () => {
    server = createServer((req, res) => {
      let text = "";
      req.on("data", (chunk) => (text += chunk));
      req.on("end", () => {
        const url = req.url ?? "";
        const body = JSON.parse(text);
        res.writeHead(200, { "content-type": "application/json" });
        if (url === "/tracer/v1/traces") {
          for (const resource of body.resourceSpans) {
            for (const scope of resource.scopeSpans) spans.push(...scope.spans);
          }
          res.end("{}");
        } else {
          res.end(JSON.stringify(openAIReply(url, body)));
        }
      });
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
    Object.assign(process.env, FI_ENV, { FI_BASE_URL: origin });

    const client = { apiKey: "placeholder", baseURL: `${origin}/v1` };
    LlamaIndex.Settings.llm = new OpenAI({ model: "gpt-4o-mini", ...client });
    LlamaIndex.Settings.embedModel = new OpenAIEmbedding({ model: "text-embedding-ada-002", ...client });
  });

  afterAll(async () => {
    for (const [name, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  });

  it("traces the query, the retrieval, the embedding and the synthesis", async () => {
    const provider = register({
      projectName: "llamaindex-test",
      projectType: ProjectType.OBSERVE,
      setGlobalTracerProvider: true,
    });
    const instrumentation = new LlamaIndexInstrumentation();
    instrumentation.manuallyInstrument(LlamaIndex);
    try {
      const index = await LlamaIndex.VectorStoreIndex.fromDocuments([new LlamaIndex.Document({ text: TEXT })]);
      const answer = await index.asQueryEngine().query({ query: QUESTION });
      expect(answer.toString()).toBe(ANSWER);
    } finally {
      instrumentation.disable();
      await provider.shutdown();
    }

    const byName = Object.fromEntries(spans.map((span) => [span.name, attributes(span)]));
    expect(Object.keys(byName).sort()).toEqual([
      "BaseEmbedding.getQueryEmbedding",
      "CompactAndRefine.synthesize",
      "RetrieverQueryEngine.query",
      "RetrieverQueryEngine.retrieve",
      "VectorIndexRetriever.retrieve",
    ]);
    expect(byName["BaseEmbedding.getQueryEmbedding"]["fi.span.kind"]).toBe("EMBEDDING");
    expect(byName["VectorIndexRetriever.retrieve"]["fi.span.kind"]).toBe("RETRIEVER");
    expect(byName["RetrieverQueryEngine.query"]["input.value"]).toContain(QUESTION);
    expect(byName["RetrieverQueryEngine.query"]["output.value"]).toContain(ANSWER);
    expect(new Set(spans.map((span) => span.traceId)).size).toBe(1);
    expect(spans.filter((span) => span.status?.code === 2)).toEqual([]);
  });
});
