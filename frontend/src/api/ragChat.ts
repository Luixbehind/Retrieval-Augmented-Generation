import { API_BASE_URL, STORAGE_KEYS } from "./client"
import type {
  ChatStreamChunks,
  ChatStreamVersion,
  RagChatRequest,
  RagChatResponse,
} from "@/types/api"

export interface RagChatStreamHandlers {
  signal?: AbortSignal
  onChunks: (chunks: ChatStreamChunks) => void
  onText: (version: ChatStreamVersion, text: string) => void
}

/** Pergunta ao chat por SSE e devolve a resposta completa (evento `fim`). Falha no evento `erro`. */
export async function streamRagChat(
  knowledgeBaseId: string,
  payload: RagChatRequest,
  { signal, onChunks, onText }: RagChatStreamHandlers,
): Promise<RagChatResponse> {
  const slug = localStorage.getItem(STORAGE_KEYS.clientSlug)
  // EventSource só faz GET e não envia cabeçalhos; por isso fetch.
  const response = await fetch(`${API_BASE_URL}/knowledge-bases/${knowledgeBaseId}/rag-chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(slug ? { "X-Client-Slug": slug } : {}) },
    body: JSON.stringify(payload),
    signal,
  })
  if (!response.ok || !response.body) {
    const body = await response.json().catch(() => null)
    throw new Error(typeof body?.detail === "string" ? body.detail : `Erro ${response.status} no chat`)
  }

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ""
  for (;;) {
    const { done, value } = await reader.read()
    if (done) throw new Error("A conexão caiu antes do fim da resposta")
    buffer += value
    const blocks = buffer.split("\n\n")
    buffer = blocks.pop() ?? ""
    for (const block of blocks) {
      const event = /^event: (.*)$/m.exec(block)?.[1]
      const data = JSON.parse(/^data: (.*)$/m.exec(block)?.[1] ?? "{}")
      if (event === "trechos") onChunks(data)
      else if (event === "texto") onText(data.versao, data.texto)
      else if (event === "fim") return data
      else if (event === "erro") throw new Error(data.mensagem)
    }
  }
}
