// Card da base na listagem (specs/004-rag-busca-hibrida, FR-019): sem pesos híbridos obsoletos.
import { cleanup, render, screen } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { afterEach, describe, expect, it } from "vitest"

import { KnowledgeBaseCard } from "./knowledge-bases-page"
import type { KnowledgeBase } from "@/types/api"

afterEach(cleanup)

const kb = {
  id: "kb-1",
  name: "Base",
  description: null,
  type: null,
  config: {
    top_k: 5,
    hybrid_weight_bm25: 0.7,
    hybrid_weight_vector: 0.3,
    similarity_threshold: 0.15,
    golden_dataset_size: 8,
    rerank_enabled: true,
  },
  status: "DRAFT",
  golden_dataset_status: "IDLE",
} as KnowledgeBase

describe("card da base", () => {
  it("mostra limiar e reranking, e não os pesos obsoletos", () => {
    render(
      <MemoryRouter>
        <KnowledgeBaseCard kb={kb} onPublish={() => {}} onDelete={() => {}} />
      </MemoryRouter>,
    )

    expect(screen.queryByText("BM25")).toBeNull()
    expect(screen.queryByText("Vetorial")).toBeNull()
    expect(screen.getByText("Limiar")).toBeTruthy()
    expect(screen.getByText("0.15")).toBeTruthy()
    expect(screen.getByText("Reranking")).toBeTruthy()
    expect(screen.getByText("ligado")).toBeTruthy()
  })
})
