"""Schemas do módulo de chat/consulta RAG de uma knowledge base."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class RetrievedChunk(BaseModel):
    """Trecho recuperado, com metadados de origem e relevância."""

    id: str = Field(description="Chunk ID")
    content: str | None = Field(default=None, description="Chunk content (LGPD)")
    title: str | None = Field(default=None, description="Document title (Cliente)")
    summary: str | None = Field(default=None, description="Document summary (Cliente)")
    article: str | None = Field(default=None, description="Article reference (LGPD)")
    section: str | None = Field(default=None, description="Section reference (LGPD)")
    score: float = Field(
        description=(
            "Similaridade de cosseno (0 a 1) entre a pergunta e o trecho. Vem também nos trechos achados só pela "
            "busca léxica, que podem ficar abaixo do similarity_threshold. A ordem da lista é a da fusão "
            "(ou do reranker), não a deste campo."
        )
    )
    source: str = Field(description="Source: LGPD or Cliente")
    fusion_score: float | None = Field(
        default=None,
        description=(
            "Score da combinação por posição das buscas léxica e vetorial (Reciprocal Rank Fusion, k=60). "
            "Só é comparável dentro da mesma resposta."
        ),
    )
    origem: Literal["lexica", "vetorial", "ambas"] | None = Field(
        default=None, description="Parte da busca híbrida que encontrou o trecho: lexica, vetorial ou ambas."
    )


class RagChatRequest(BaseModel):
    """Pergunta enviada ao chat de consulta RAG de uma knowledge base."""

    query: str = Field(
        min_length=1,
        description="Texto da pergunta a ser buscada via retrieval híbrido, nas versões da base.",
        examples=["Quais dados pessoais a tabela de usuários armazena e por quanto tempo?"],
    )


class RagChatResponse(BaseModel):
    """Resposta do chat: sempre traz o resultado do rascunho (EDIT, nunca exige publicação) e,
    quando existir uma versão publicada, também traz o resultado da PUBLISHED para comparação."""

    similarity_threshold: float = Field(
        description=(
            "Similaridade de cosseno mínima: descarta só trechos achados apenas pela busca vetorial; trechos achados "
            "pela busca léxica permanecem mesmo abaixo dele."
        )
    )
    latency_ms: int = Field(description="Tempo total de processamento da consulta, em milissegundos.")
    edited: list[RetrievedChunk] = Field(description="Trechos recuperados do conteúdo em edição (EDIT)")
    edited_answer: str | None = Field(default=None, description="Resposta gerada a partir do conteúdo em edição")
    published: list[RetrievedChunk] = Field(
        default_factory=list, description="Trechos recuperados do conteúdo publicado (PUBLISHED), se houver"
    )
    published_answer: str | None = Field(
        default=None, description="Resposta gerada a partir do conteúdo publicado, se houver"
    )
