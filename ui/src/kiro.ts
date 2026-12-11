export function kiroLabel(k: any): string {
  if (k.logged_in) return "ok";
  return ({ bridge_down: "bridge down", bridge_token: "bridge token", bridge_error: "bridge error", cli_missing: "cli missing", timeout: "timed out" } as Record<string, string>)[k.state] ?? "login needed";
}

export function kiroHint(k: any): string {
  return ({
    bridge_down: "Run .\\scripts\\start-bridge.ps1",
    bridge_token: "Restart the bridge so BRIDGE_TOKEN matches .env",
    bridge_error: k.detail,
    cli_missing: "Install kiro-cli or set KIRO_CLI_PATH",
    timeout: "kiro-cli whoami is slow. Check the network",
  } as Record<string, string>)[k.state] ?? "Run kiro-cli login";
}
