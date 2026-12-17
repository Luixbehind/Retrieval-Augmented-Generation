"""Cliente HTTP da API da RAG para o comando de avaliação (research D1 da feature 002)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx

_MIME = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".sql": "text/plain",
    ".json": "application/json",
}


class ApiError(RuntimeError):
    """Resposta de erro da API numa etapa de um cenário (o cenário fica com status "falhou")."""


class ApiUnavailableError(ApiError):
    """API fora do ar ou inalcançável (código de saída 2 do comando)."""


class ClientNotFoundError(ApiUnavailableError):
    pass


class RagApiClient:
    def __init__(
        self,
        base_url: str,
        client_slug: str,
        *,
        transport: httpx.BaseTransport | None = None,
        poll_seconds: float = 5.0,
        timeout_seconds: float = 30 * 60,
    ) -> None:
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"X-Client-Slug": client_slug},
            transport=transport,
            timeout=120.0,
        )
        self.client_slug = client_slug
        self.poll_seconds = poll_seconds
        self.timeout_seconds = timeout_seconds

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, path: str, *, retry_until: float | None = None, **kwargs: Any) -> dict[str, Any]:
        """`retry_until` (instante de `time.monotonic`): nos pollings, falhas de transporte transitórias
        (timeout de leitura, conexão recusada por um instante) são repetidas até esse prazo."""
        while True:
            try:
                response = self._http.request(method, path, **kwargs)
                break
            except httpx.TransportError as exc:
                if retry_until is not None and time.monotonic() < retry_until:
                    time.sleep(self.poll_seconds)
                    continue
                raise ApiUnavailableError(f"API indisponível em {self._http.base_url}: {exc}") from exc
        if response.status_code >= 400:
            raise ApiError(f"{method} {path} → HTTP {response.status_code}: {response.text[:200]}")
        if response.status_code == 204 or not response.content:
            return {}
        return response.json()

    def ensure_client_exists(self) -> None:
        try:
            response = self._http.get(f"/clients/by-slug/{self.client_slug}")
        except httpx.HTTPError as exc:
            raise ApiUnavailableError(f"API indisponível em {self._http.base_url}: {exc}") from exc
        if response.status_code == 404:
            raise ClientNotFoundError(f"cliente {self.client_slug!r} não existe; crie-o com POST /clients")
        if response.status_code >= 400:
            raise ApiUnavailableError(f"GET /clients/by-slug → HTTP {response.status_code}")

    def create_knowledge_base(self, name: str) -> dict[str, Any]:
        return self._request("POST", "/knowledge-bases", json={"name": name, "type": "avaliacao"})

    def analyze(self, knowledge_base_id: str, schema_path: Path, terms_path: Path) -> str:
        files = {
            "schema_file": (schema_path.name, schema_path.read_bytes(), _MIME.get(schema_path.suffix, "text/plain")),
            "terms_file": (terms_path.name, terms_path.read_bytes(), _MIME[terms_path.suffix]),
        }
        payload = self._request(
            "POST", "/lgpd-compliance/analyze", data={"knowledge_base_id": knowledge_base_id}, files=files
        )
        return str(payload["report_id"])

    def _poll(self, path: str, done: set[str], status_key: str) -> dict[str, Any]:
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            payload = self._request("GET", path, retry_until=deadline)
            if payload.get(status_key) in done:
                return payload
            if time.monotonic() > deadline:
                raise TimeoutError(f"tempo esgotado esperando {path}")
            time.sleep(self.poll_seconds)

    def wait_report(self, report_id: str) -> dict[str, Any]:
        return self._poll(f"/lgpd-compliance/report/{report_id}/status", {"COMPLETED", "FAILED"}, "processing_status")

    def publish(self, knowledge_base_id: str) -> None:
        self._request("POST", f"/knowledge-bases/{knowledge_base_id}/publish")

    def wait_golden_regeneration(self, knowledge_base_id: str) -> None:
        """O publish agenda a regeneração do golden dataset (apaga as perguntas existentes e gera novas
        pelo LLM). Espera ela terminar para que as perguntas do cenário não sejam apagadas depois."""
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            bases = self._request("GET", "/knowledge-bases", retry_until=deadline).get("bases", [])
            base = next((b for b in bases if str(b.get("id")) == knowledge_base_id), None)
            if base is None:
                raise ApiError(f"base {knowledge_base_id} não encontrada após o publish")
            if base.get("golden_dataset_status") != "PENDING":
                return
            if time.monotonic() > deadline:
                raise TimeoutError("tempo esgotado esperando a regeneração do golden dataset")
            time.sleep(self.poll_seconds)

    def list_golden_question_ids(self, knowledge_base_id: str) -> list[str]:
        payload = self._request("GET", f"/knowledge-bases/{knowledge_base_id}/golden-questions")
        return [str(question["id"]) for question in payload.get("questions", [])]

    def delete_golden_question(self, knowledge_base_id: str, question_id: str) -> None:
        self._request("DELETE", f"/knowledge-bases/{knowledge_base_id}/golden-questions/{question_id}")

    def add_golden_question(self, knowledge_base_id: str, question: str, reference_answer: str) -> None:
        self._request(
            "POST",
            f"/knowledge-bases/{knowledge_base_id}/golden-questions",
            json={"question": question, "reference_answer": reference_answer},
        )

    def run_evaluation(self, knowledge_base_id: str) -> dict[str, Any]:
        run = self._request("POST", f"/knowledge-bases/{knowledge_base_id}/evaluations/runs")
        return self._poll(
            f"/knowledge-bases/{knowledge_base_id}/evaluations/runs/{run['id']}", {"COMPLETED", "FAILED"}, "status"
        )
