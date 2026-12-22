export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
export type Status = 'running' | 'done' | 'error' | 'aborted' | 'interrupted';
export interface Usage { calls?: number; input?: number; output?: number; cache_read?: number; cache_write?: number }
/** Long results/arguments arrive as previews: ``data_lazy``/``args_lazy`` are set, ``*_chars`` is the full length and /api/tool-data serves the rest. */
export interface ToolCall {
  id?: string; name: string; args?: Json; args_lazy?: boolean; args_chars?: number;
  data?: Json; data_lazy?: boolean; data_chars?: number; status: string; ok?: boolean; seconds?: number;
}
export interface Turn {
  turn: number; summary?: string; thinking?: string; reply?: string;
  status?: Status; tools: ToolCall[]; usage?: Usage; llm?: LlmTiming;
  /** Set by the swarm worker: whether ``reply`` is for the user. Absent on older turns. */
  audience?: 'user' | 'process';
}
/** ``started`` (Unix seconds) is set while the call is in flight; ``seconds``/``ttft`` once it ends. */
export interface LlmTiming { seconds?: number; ttft?: number | null; started?: number }
export interface MessageStatsSummary {
  steps: number; llm: number; tools: number; ttft: number; ttft_n: number;
  gen_out: number; gen_sec: number; input: number; output: number; cached: number; usage_seen: boolean;
}
export interface HistoryStatsSummary extends MessageStatsSummary {
  /** Number of messages summarized (``messages[0 .. end - 1]``). */
  end: number;
  runs: number;
}
export interface Message {
  /** Historical index entry. The body is fetched only when this page is visible. */
  page_stub?: boolean;
  text_digest?: string;
  stats?: MessageStatsSummary;
  role: 'user' | 'assistant'; text?: string; status?: Status; error?: string;
  turns?: Turn[]; usage?: Usage; model?: string; reasoning_effort?: string; run_id?: string;
  /** Outline-only stub for an older message; fetch `/api/messages` for full turns. */
  partial?: boolean;
  /** Raw assistant text duplicates structured turns and arrived as a preview; fetch `/api/messages?...&full_text=1` for full text. */
  text_lazy?: boolean;
  text_chars?: number;
  /** Unix seconds at message creation; absent for historical messages. */
  created_at?: number;
  /** Plugin-provided transcript notes, e.g. steered user messages, placed after ``turn``. */
  notes?: MessageNote[];
  /** Files sent with a user message. */
  attachments?: Attachment[];
  /** Who started the run when not the user, e.g. "conductor" wake-ups. */
  source?: string;
  /** Structured machine notices; historical messages may only have text. */
  metadata?: { conductor?: {
    /** Additional notice kinds and their fields belong to extensions. */
    kind: string; [key: string]: unknown;
    mode?: 'conductor' | 'autopilot';
    tasks?: { id: string; title: string; status: string; failure_kind?: string | null; retryable?: boolean }[];
    running?: number; title?: string;
  }; [key: string]: unknown };
}
export interface Attachment { id?: string; name: string; mime: string; size: number; image: boolean; url: string; path?: string }
export interface MessageNote { kind: string; text: string; turn: number; created_at?: number; /** Plugin-specific structured payload; ``text`` is the plain fallback. */ data?: unknown }
export interface Project { id: string; name: string; workspace: string; updated?: number; pinned?: number }
export interface Scope { project_id?: string | null; project?: Project | null; workspace?: string; default_workspace?: string; projects: Project[] }
export interface Session { id: string; title: string; project_id?: string | null; workspace?: string; parent_id?: string | null; updated?: number; pinned?: number; running?: boolean; unread?: boolean }
export interface Run {
  id: string; session_id: string; source: string; status: Status | 'cancelling'; seq: number;
  workspace: string; project_id?: string | null; created: number; ended?: number | null; error?: string | null;
}
export interface MessagePage {
  /** Wire-only offset. The host exposes a sparse array with absolute row indices. */
  messages_start?: number;
  messages_total?: number;
  /** Aggregate stats for ``messages[0 .. end - 1]`` omitted from a tail-only page. */
  history_stats?: HistoryStatsSummary;
}
export interface RunEvent extends MessagePage {
  run_id: string; session_id: string; seq: number; run?: Run;
  messages?: Message[]; message?: Message; name?: string; data?: Json;
  /** Durable run events: message fields (``head``) and the one turn they changed. */
  patch?: { head?: Partial<Message>; turn?: Turn };
}
export interface RuntimeModel { id: string; name?: string; model?: string; provider?: string; provider_id?: string }
export interface RuntimeCatalog { current: string; items: RuntimeModel[] }
export interface Effort { current: string; options: string[]; /** Level used when nothing is picked. */ default?: string | null }
export interface AgentPreset { id: string; name: string; name_zh?: string; description?: string; description_zh?: string; builtin?: boolean }
export interface PresetCatalog { current: string | null; missing?: string | null; items: AgentPreset[]; errors?: string[] }
// A desktop window a web plugin declares (register(desktop=[...])); only the desktop shell opens it.
export interface DesktopWindow {
  id: string; page: string; url: string; kind: 'overlay' | 'window'; anchor?: string; title?: string;
  width?: number; height?: number; focusable?: boolean; tray?: string; data?: Record<string, unknown>;
}
export interface WebManifest { name: string; rev: number; script?: string; style?: string; head?: string; order?: number; desktop?: DesktopWindow[] }
export interface HostState extends MessagePage {
  _snapshot_id?: string;
  running: boolean; messages: Message[]; session_id?: string; sessions?: Session[];
  web_plugins?: WebManifest[]; scope?: Scope; plugins_enabled?: boolean;
  models?: RuntimeCatalog; effort?: Effort; presets?: PresetCatalog; parallel_runs?: boolean; run_id?: string | null; runs?: Run[];
  /** Model/effort picked during this chat's run; applied when the run ends. */
  queued?: { model?: RuntimeModel['id']; effort?: string | null };
  local?: { url: string; host: string; port: number }; [key: string]: unknown;
}
export interface NoticeAction { label: string; onClick: () => void }
export interface HostSnapshot { state: HostState; connected: boolean; changing: boolean; notice: string; noticeAction?: NoticeAction; switchingSession?: Pick<Session, 'id' | 'title'> }
export interface ModelValues { name?: string; model?: string; protocol?: string; apibase?: string; apikey?: string; context_win?: number }
export interface ModelEntry { key: string; protocol: string; provider?: string; values: ModelValues; has_key?: boolean; url_hidden?: boolean;
  options?: Record<string, string | number | boolean>; options_hidden?: string[] }
export interface ProviderEntry { id: string; values: ModelValues; has_key?: boolean; url_hidden?: boolean; models?: number; same_as?: string | null }
export interface MixinValues { llm_keys?: string[]; max_retries?: number | null; base_delay?: number | null; spring_back?: number | null }
export interface MixinEntry { key: string; members: string[]; member_keys: (string | null)[]; indexed: boolean; values: MixinValues }
export interface ModelConfig {
  entries: ModelEntry[]; providers: ProviderEntry[]; mixins?: MixinEntry[]; revision: string; writable: boolean;
  reason?: string; source?: string; format?: string;
}
export interface ModelResult { config: ModelConfig; state: HostState }
export interface PluginField {
  type: 'boolean' | 'integer' | 'string' | 'choice'; label?: string; label_zh?: string;
  description?: string; description_zh?: string; multiline?: boolean; min?: number; max?: number; secret?: boolean;
  options?: { value: string; label?: string; label_zh?: string }[];
}
export interface PluginSourceMeta {
  type?: string; url?: string; ref?: string | null; commit?: string | null; filename?: string;
  subdir?: string | null; version?: string; built_frontend?: boolean; installed_at?: number;
}
export interface PluginInfo {
  name: string; version?: string; state: string; category?: string; description?: string; description_zh?: string;
  enabled: boolean; protected?: boolean; overridden?: boolean; restart_required?: boolean; hot?: boolean; run_safe?: boolean; source?: 'user' | 'builtin';
  source_meta?: PluginSourceMeta | null;
  requires?: string[]; provides?: string[]; dependents?: string[]; missing?: string[];
  packages?: string[]; missing_packages?: string[]; worker_only?: boolean; workers?: string[];
  error?: string; fields: Record<string, PluginField>; config: Record<string, Json>; secrets_set?: string[];
}
export interface PluginInstallJob { name: string; packages: string[]; index_url: string; state: 'running' | 'ok' | 'failed'; ok: boolean; started: number; finished?: number | null; log: string }
export interface PluginCatalog { items: PluginInfo[]; revision: string; profile: string; restart_required: boolean; install_job?: PluginInstallJob | null; package_index?: string }

declare global {
  interface Window {
    GAH_LANG: 'zh' | 'en'; T: (zh: string, en: string) => string;
    GAHOutput: {
      setMarkdown(node: HTMLElement, text: string, streaming?: boolean, opts?: { baseDir?: string }): void;
      toolSummary(name: string, args?: Json): { kind: string; tool: string; target: string; detail: string };
      isAskUser(name: string): boolean;
      askUserPayload(name: string, args?: Json, data?: Json): { question: string; candidates: string[] } | null;
      copyButton(getText: () => string, label?: string): HTMLButtonElement;
      copyText?: (text: string) => Promise<void>;
      copyImage?: (source: HTMLImageElement | string) => Promise<void>;
    };
    GAHFiles: {
      ref(path: string): import('./sdk').FileRef;
      url(path: string, opts?: { download?: boolean; info?: boolean; site?: boolean }): string;
      localPath(raw: string): string;
      open(ref: import('./sdk').FileRef | string, event?: MouseEvent): Promise<boolean>;
      addOpener(fn: import('./sdk').FileOpener): () => void;
      preview?: (src: string, name?: string, path?: string, kind?: 'image' | 'video') => void;
      previewDoc?: (ref: import('./sdk').FileRef | string, opts?: { source?: boolean; fullscreen?: boolean }) => void;
    };
  }
}
