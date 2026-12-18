// Ambiente dos testes de componente (Vitest + jsdom). O jsdom não implementa ResizeObserver, usado pelos
// componentes Radix (ex.: Switch); um stub sem efeito basta para os testes.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

globalThis.ResizeObserver ??= ResizeObserverStub as unknown as typeof ResizeObserver
