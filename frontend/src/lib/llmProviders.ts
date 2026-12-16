export type LlmProviderId =
  | "openai"
  | "openrouter"
  | "groq"
  | "google"
  | "ollama"
  | "openai_compatible";

export interface LlmProvider {
  id: LlmProviderId;
  label: string;
  baseUrl: string;
  models: string[];
  apiKeyRequired: boolean;
}

export const LLM_PROVIDERS: LlmProvider[] = [
  {
    id: "openai",
    label: "OpenAI",
    baseUrl: "https://api.openai.com/v1",
    models: ["gpt-4.1", "gpt-4.1-mini", "gpt-4o", "gpt-4o-mini"],
    apiKeyRequired: true,
  },
  {
    id: "openrouter",
    label: "OpenRouter",
    baseUrl: "https://openrouter.ai/api/v1",
    models: [
      "openai/gpt-4.1",
      "openai/gpt-4.1-mini",
      "anthropic/claude-sonnet-4",
      "google/gemini-2.5-pro",
    ],
    apiKeyRequired: true,
  },
  {
    id: "groq",
    label: "Groq",
    baseUrl: "https://api.groq.com/openai/v1",
    models: [
      "llama-3.3-70b-versatile",
      "llama-3.1-8b-instant",
      "openai/gpt-oss-120b",
      "openai/gpt-oss-20b",
    ],
    apiKeyRequired: true,
  },
  {
    id: "google",
    label: "Google Gemini",
    baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai/",
    models: ["gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.0-flash"],
    apiKeyRequired: true,
  },
  {
    id: "ollama",
    label: "Ollama (local)",
    baseUrl: "http://localhost:11434/v1",
    models: ["llama3.3", "llama3.2", "qwen3", "deepseek-r1", "gemma3"],
    apiKeyRequired: false,
  },
  {
    id: "openai_compatible",
    label: "OpenAI-compatible gateway",
    baseUrl: "",
    models: [],
    apiKeyRequired: true,
  },
];

export const DEFAULT_LLM_PROVIDER = LLM_PROVIDERS[0];

export function findLlmProvider(id: string): LlmProvider | undefined {
  return LLM_PROVIDERS.find((provider) => provider.id === id);
}
