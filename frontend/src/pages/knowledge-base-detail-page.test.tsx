// Testes de componente da página da base (specs/004-rag-busca-hibrida, FR-019).
import { cleanup, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { afterEach, describe, expect, it, vi } from "vitest"

import type { KnowledgeBase, RetrievedChunk } from "@/types/api"

const updateKnowledgeBase = vi.fn()
vi.mock("@/api/knowledgeBases", () => ({
  deleteKnowledgeBase: vi.fn(),
  listKnowledgeBases: vi.fn(),
  publishKnowledgeBase: vi.fn(),
  updateKnowledgeBase: (...args: unknown[]) => updateKnowledgeBase(...args),
}))

const { ConfigTab, ResultColumn } = await import("./knowledge-base-detail-page")

afterEach(() => {
  cleanup()
  updateKnowledgeBase.mockReset()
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
