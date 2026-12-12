/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import adventureSchema from "../app/core/authoring/adventure-v1.schema.json" with { type: "json" };
import adventureSchemaV2 from "../app/core/authoring/adventure-v2.schema.json" with { type: "json" };

const adventureSchemaId = "virtual:adventure-schema";
const adventureSchemaV2Id = "virtual:adventure-schema-v2";

// Сборка кладётся рядом с сервером: FastAPI раздаёт app/web/dist как одностраничный клиент.
export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    {
      name: "adventure-schema",
      resolveId(id) {
        if (id === adventureSchemaId || id === adventureSchemaV2Id) return `\0${id}`;
      },
      load(id) {
        if (id === `\0${adventureSchemaId}`) return `export default ${JSON.stringify(adventureSchema)};`;
        if (id === `\0${adventureSchemaV2Id}`) return `export default ${JSON.stringify(adventureSchemaV2)};`;
      },
    },
  ],
  build: { outDir: "../app/web/dist", emptyOutDir: true },
  server: {
    proxy: {
      "/api": "http://localhost:8000",
      "/ws": { target: "ws://localhost:8000", ws: true },
    },
  },
  test: { environment: "jsdom" },
});
