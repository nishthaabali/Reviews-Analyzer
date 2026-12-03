/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** The dashboard API (pulse serve), e.g. http://localhost:8000. Not a secret. */
  readonly VITE_API_BASE_URL: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
