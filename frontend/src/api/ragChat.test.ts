// Leitor do streaming do chat (specs/005-rag-modelo-llm, FR-011).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { STORAGE_KEYS } from "./client"
import { streamRagChat } from "./ragChat"

const FIM = { similarity_threshold: 0.1, latency_ms: 5, edited: [], published: [], edited_answer: "Olá" }

function sse(event: string, data: unknown) {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
}

/** Corpo entregue em pedaços de `size` bytes, para cortar eventos e acentos no meio. */
function respond(text: string, size = 7) {
  const bytes = new TextEncoder().encode(text)
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (let i = 0; i < bytes.length; i += size) controller.enqueue(bytes.slice(i, i + size))
      controller.close()
    },
  })
  fetchMock.mockResolvedValue(new Response(body, { status: 200 }))
}

const fetchMock = vi.fn()
const handlers = { onChunks: vi.fn(), onText: vi.fn() }

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock)
  localStorage.setItem(STORAGE_KEYS.clientSlug, "acme")
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.resetAllMocks()
  localStorage.clear()
})

describe("streamRagChat", () => {
  it("entrega trechos e texto na ordem e devolve o fim", async () => {
    respond(
      sse("trechos", { edited: [], published: [], similarity_threshold: 0.1 }) +
        sse("texto", { versao: "edited", texto: "Olá" }) +
        sse("texto", { versao: "published", texto: "Eliminação\n\nfim" }) +
        sse("fim", FIM),
    )

    await expect(streamRagChat("kb", { query: "q" }, handlers)).resolves.toEqual(FIM)

    expect(handlers.onChunks).toHaveBeenCalledTimes(1)
    expect(handlers.onText.mock.calls).toEqual([["edited", "Olá"], ["published", "Eliminação\n\nfim"]])
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toContain("/knowledge-bases/kb/rag-chat/stream")
    expect(init.headers["X-Client-Slug"]).toBe("acme")
  })

  it("falha com a mensagem do evento erro", async () => {
    respond(sse("texto", { versao: "edited", texto: "a" }) + sse("erro", { mensagem: "modelo ausente" }))

    await expect(streamRagChat("kb", { query: "q" }, handlers)).rejects.toThrow("modelo ausente")
    expect(handlers.onText).toHaveBeenCalledTimes(1)
  })

  it("falha se a conexão cai antes do fim", async () => {
    respond(sse("texto", { versao: "edited", texto: "a" }))

    await expect(streamRagChat("kb", { query: "q" }, handlers)).rejects.toThrow("conexão caiu")
  })

  it("usa o detail da API quando o streaming não começa", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ detail: "Knowledge base not found" }), { status: 404 }))

    await expect(streamRagChat("kb", { query: "q" }, handlers)).rejects.toThrow("Knowledge base not found")
  })
})
