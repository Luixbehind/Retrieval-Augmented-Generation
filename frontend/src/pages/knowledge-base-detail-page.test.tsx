// Testes de componente da página da base (specs/004-rag-busca-hibrida, FR-019).
import { fireEvent, act, cleanup, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { afterEach, describe, expect, it, vi } from "vitest"

import type { RagChatStreamHandlers } from "@/api/ragChat"
import type { KnowledgeBase, RagChatResponse, RetrievedChunk } from "@/types/api"

const updateKnowledgeBase = vi.fn()
vi.mock("@/api/knowledgeBases", () => ({
  deleteKnowledgeBase: vi.fn(),
  listKnowledgeBases: vi.fn(),
  publishKnowledgeBase: vi.fn(),
  updateKnowledgeBase: (...args: unknown[]) => updateKnowledgeBase(...args),
}))

const streamRagChat = vi.fn()
vi.mock("@/api/ragChat", () => ({ streamRagChat: (...args: unknown[]) => streamRagChat(...args) }))

const { ChatTab, ConfigTab, ResultColumn } = await import("./knowledge-base-detail-page")

afterEach(() => {
  cleanup()
  updateKnowledgeBase.mockReset()
  streamRagChat.mockReset()
})

function kb(config: Partial<KnowledgeBase["config"]> = {}): KnowledgeBase {
  return {
    id: "kb-1",
    name: "Base",
    description: null,
    type: null,
    config: {
      top_k: 5,
      hybrid_weight_bm25: 0.7,
      hybrid_weight_vector: 0.3,
      similarity_threshold: 0.1,
      golden_dataset_size: 8,
      ...config,
    },
    status: "DRAFT",
    golden_dataset_status: "IDLE",
  } as KnowledgeBase
}

function renderWithQuery(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

const chunks: RetrievedChunk[] = [
  { id: "c1", content: "Consentimento", article: "Art. 7", score: 0.42, source: "LGPD", fusion_score: 0.0325, origem: "ambas" },
  { id: "c2", content: "Eliminação", article: "Art. 18", score: 0.03, source: "LGPD", fusion_score: 0.0161, origem: "lexica" },
]

describe("trechos do chat", () => {
  it("mostram a origem e o fusion_score de cada trecho", async () => {
    render(<ResultColumn title="Rascunho" chunks={chunks} accent="default" similarityThreshold={0.1} />)

    await userEvent.click(screen.getByRole("button", { name: /ver trechos/i }))

    expect(screen.getByText("ambas")).toBeTruthy()
    expect(screen.getByText("léxica")).toBeTruthy()
    expect(screen.getByText("fusão 0.0325")).toBeTruthy()
    expect(screen.getByText("fusão 0.0161")).toBeTruthy()
  })
})

describe("configuração da base", () => {
  it("não mostra os pesos híbridos obsoletos nem os envia no PATCH", async () => {
    updateKnowledgeBase.mockResolvedValue(kb())
    renderWithQuery(<ConfigTab kb={kb()} onSaved={() => {}} />)

    expect(screen.queryByText(/peso bm25/i)).toBeNull()
    expect(screen.queryByText(/peso vetorial/i)).toBeNull()

    await userEvent.click(screen.getByRole("button", { name: /salvar/i }))

    expect(updateKnowledgeBase).toHaveBeenCalledTimes(1)
    const [, payload] = updateKnowledgeBase.mock.calls[0]
    expect(payload.config).not.toHaveProperty("hybrid_weight_bm25")
    expect(payload.config).not.toHaveProperty("hybrid_weight_vector")
  })
})

describe("reranking (LLM)", () => {
  it("o switch reflete config.rerank_enabled", () => {
    renderWithQuery(<ConfigTab kb={kb({ rerank_enabled: true })} onSaved={() => {}} />)
    expect(screen.getByRole("switch", { name: /reranking/i }).getAttribute("aria-checked")).toBe("true")
    cleanup()

    renderWithQuery(<ConfigTab kb={kb()} onSaved={() => {}} />)
    expect(screen.getByRole("switch", { name: /reranking/i }).getAttribute("aria-checked")).toBe("false")
  })

  it("envia rerank_enabled no PATCH e preserva as outras chaves da busca", async () => {
    updateKnowledgeBase.mockResolvedValue(kb())
    renderWithQuery(<ConfigTab kb={kb({ candidates_per_part: 80 })} onSaved={() => {}} />)

    await userEvent.click(screen.getByRole("switch", { name: /reranking/i }))
    await userEvent.click(screen.getByRole("button", { name: /salvar/i }))

    const [, payload] = updateKnowledgeBase.mock.calls[0]
    expect(payload.config.rerank_enabled).toBe(true)
    expect(payload.config.candidates_per_part).toBe(80)
    expect(payload.config).not.toHaveProperty("hybrid_weight_bm25")
  })
})

describe("chat em streaming (specs/005-rag-modelo-llm, FR-011)", () => {
  const published: RetrievedChunk[] = [{ id: "p1", content: "Publicado", score: 0.5, source: "LGPD" }]

  async function ask() {
    const control = {} as {
      handlers: RagChatStreamHandlers
      resolve: (r: RagChatResponse) => void
      reject: (e: Error) => void
    }
    streamRagChat.mockImplementation((_kb: string, _payload: unknown, handlers: RagChatStreamHandlers) => {
      control.handlers = handlers
      return new Promise((resolve, reject) => Object.assign(control, { resolve, reject }))
    })
    const view = renderWithQuery(<ChatTab knowledgeBaseId="kb-1" />)
    await userEvent.type(screen.getByPlaceholderText(/digite sua pergunta/i), "pergunta")
    await userEvent.click(screen.getByRole("button", { name: /enviar/i }))
    return { control, view }
  }

  it("mostra o texto surgindo e a publicada aguardando", async () => {
    const { control } = await ask()
    expect(screen.getByText("Consultando...")).toBeTruthy()

    act(() => control.handlers.onChunks({ edited: chunks, published, similarity_threshold: 0.1 }))
    expect(screen.getByText("Gerando resposta...")).toBeTruthy()
    expect(screen.getByText("Aguardando o rascunho terminar...")).toBeTruthy()

    act(() => control.handlers.onText("edited", "Olá"))
    act(() => control.handlers.onText("edited", " mundo"))
    expect(screen.getByText("Olá mundo")).toBeTruthy()
    expect(screen.queryByText("Gerando resposta...")).toBeNull()

    act(() => control.handlers.onText("published", "Publicada"))
    expect(screen.queryByText("Aguardando o rascunho terminar...")).toBeNull()

    await act(async () =>
      control.resolve({
        edited: chunks,
        published,
        similarity_threshold: 0.1,
        latency_ms: 42,
        edited_answer: "Olá mundo",
        published_answer: "Publicada",
      }),
    )
    expect(screen.getByText("Respondido em 42 ms")).toBeTruthy()
  })

  it("uma geração para ambas preenche as duas colunas", async () => {
    const { control } = await ask()

    act(() => control.handlers.onChunks({ edited: chunks, published, similarity_threshold: 0.1 }))
    act(() => control.handlers.onText("ambas", "Igual"))

    expect(screen.getAllByText("Igual")).toHaveLength(2)
  })

  it("no erro, mantém o texto já recebido", async () => {
    const { control } = await ask()

    act(() => control.handlers.onChunks({ edited: chunks, published, similarity_threshold: 0.1 }))
    act(() => control.handlers.onText("edited", "Parcial"))
    await act(async () => control.reject(new Error("modelo caiu")))

    expect(screen.getByText("Parcial")).toBeTruthy()
    expect(screen.getByText("modelo caiu")).toBeTruthy()
    expect(screen.queryByText("Aguardando o rascunho terminar...")).toBeNull()
  })

  it("trechos da publicada que chegam depois não apagam o rascunho", async () => {
    const { control } = await ask()

    act(() => control.handlers.onChunks({ edited: chunks, published: [], similarity_threshold: 0.1 }))
    act(() => control.handlers.onText("edited", "Rascunho pronto"))
    act(() => control.handlers.onChunks({ edited: chunks, published, similarity_threshold: 0.1 }))

    expect(screen.getByText("Rascunho pronto")).toBeTruthy()
    expect(screen.getByText("Publicado", { selector: "*:not(p)" })).toBeTruthy()
  })

  it("avisa que a publicada ainda está sendo buscada", async () => {
    const { control } = await ask()

    act(() => control.handlers.onChunks({ edited: [], published: [], published_pending: true, similarity_threshold: 0.1 }))
    expect(screen.getByText("Buscando a versão publicada...")).toBeTruthy()
    expect(screen.queryByText("Nenhum resultado.")).toBeNull()

    act(() => control.handlers.onChunks({ edited: [], published, published_pending: false, similarity_threshold: 0.1 }))
    expect(screen.queryByText("Buscando a versão publicada...")).toBeNull()
    expect(screen.getByText("Gerando resposta...")).toBeTruthy()
  })

  it("mostra a coluna da publicada ao lado do rascunho enquanto ela é buscada", async () => {
    const { control } = await ask()

    act(() => control.handlers.onChunks({ edited: chunks, published: [], published_pending: true, similarity_threshold: 0.1 }))
    act(() => control.handlers.onText("edited", "Rascunho pronto"))

    expect(screen.getByText("Rascunho pronto")).toBeTruthy()
    expect(screen.getByText("Buscando a versão publicada...")).toBeTruthy()
  })

  it("não puxa a tela para o fim quando o usuário rolou para cima", async () => {
    const { control } = await ask()
    const area = screen.getByTestId("chat-scroll")
    Object.defineProperties(area, { scrollHeight: { value: 1000 }, clientHeight: { value: 200 } })
    act(() => control.handlers.onChunks({ edited: chunks, published: [], similarity_threshold: 0.1 }))

    fireEvent.scroll(area, { target: { scrollTop: 100 } })
    act(() => control.handlers.onText("edited", "a"))
    expect(area.scrollTop).toBe(100)

    fireEvent.scroll(area, { target: { scrollTop: 790 } })
    act(() => control.handlers.onText("edited", "b"))
    expect(area.scrollTop).toBe(1000)
  })

  it("sair da tela cancela a geração", async () => {
    const { control, view } = await ask()

    view.unmount()

    expect(control.handlers.signal?.aborted).toBe(true)
  })
})
