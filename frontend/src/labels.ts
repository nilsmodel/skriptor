// User-friendly German labels — keep technical jargon out of the UI.

export const STATUS_LABEL: Record<string, string> = {
  pending: "Wartet",
  queued: "In Warteschlange",
  running: "Läuft",
  succeeded: "Fertig",
  failed: "Fehlgeschlagen",
  canceled: "Abgebrochen",
};

export const STAGE_LABEL: Record<string, string> = {
  download: "Wird geladen",
  validate: "Wird geprüft",
  transcribe: "Text wird erkannt",
  align: "Zeiten werden zugeordnet",
  diarize: "Sprecher werden erkannt",
  done: "Fertig",
  queued: "In Warteschlange",
  canceled: "Abgebrochen",
  failed: "Fehler",
};

// Whisper models expressed as a speed/quality trade-off, not model jargon.
export const MODEL_LABEL: Record<string, string> = {
  tiny: "Sehr schnell · einfache Qualität",
  base: "Schnell · gute Qualität",
  small: "Ausgewogen",
  medium: "Sehr genau",
  "large-v3": "Beste Qualität (empfohlen)",
};

export const FORMAT_LABEL: Record<string, string> = {
  txt: "Text (.txt)",
  srt: "Untertitel (.srt)",
  vtt: "Untertitel (.vtt)",
  tsv: "Tabelle (.tsv)",
  json: "Rohdaten (.json)",
};

export const STATUS_FILTER_OPTIONS: { value: string; label: string }[] = [
  { value: "", label: "Alle Status" },
  { value: "running", label: "Läuft" },
  { value: "queued", label: "In Warteschlange" },
  { value: "succeeded", label: "Fertig" },
  { value: "failed", label: "Fehlgeschlagen" },
  { value: "canceled", label: "Abgebrochen" },
];

export const statusLabel = (s: string) => STATUS_LABEL[s] ?? s;
export const stageLabel = (s?: string | null) => (s ? (STAGE_LABEL[s] ?? s) : "");
export const modelLabel = (m: string) => MODEL_LABEL[m] ?? m;
export const formatLabel = (f: string) => FORMAT_LABEL[f] ?? f.toUpperCase();
