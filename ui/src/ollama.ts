export function ollamaLabel(o: any): string {
  return o.connected ? "connected" : "not reachable";
}

export function ollamaHint(o: any): string {
  if (o.connected) return o.models?.length ? `${o.models.length} model(s) available` : "";
  return o.detail ?? "Start Ollama and check OLLAMA_BASE_URL in .env";
}
