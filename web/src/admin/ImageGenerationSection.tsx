import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import ActionButton, { Spinner } from "../components/ActionButton";
import { api } from "../lib/api";
import type { ImageGenerationCheckOut, ImageGenerationIn, ImageGenerationOut } from "../lib/api.gen";

type Provider = ImageGenerationIn["provider"];

const endpoint = "/api/admin/image-generation";
const queryKey = ["admin-image-generation"];

export default function ImageGenerationSection({ superAdmin }: { superAdmin: boolean }) {
  const qc = useQueryClient();
  const [choice, setChoice] = useState<Provider | null>(null);
  const { data, error, isPending } = useQuery({
    queryKey,
    queryFn: () => api<ImageGenerationOut>(endpoint),
  });
  const selected = choice ?? data?.provider;
  const checkProvider = selected ?? data?.server_provider;
  const check = useMutation({
    mutationFn: (provider: Provider) => api<ImageGenerationCheckOut>(`${endpoint}/check`, { body: { provider } }),
  });
  const currentCheck = check.variables === checkProvider ? check.data : undefined;
  const checkError = check.variables === checkProvider ? check.error : null;

  return (
    <section className="card flex flex-col gap-4 border border-line bg-surface p-5 sm:p-6">
      <div>
        <h2 className="font-heading text-xl font-bold text-ink sm:text-2xl">Генерация изображений</h2>
        <p className="mt-1 text-sm text-muted">Провайдер для портретов, обложек, иллюстраций, подложек карт и иконок.</p>
      </div>
      {isPending && <p role="status" className="text-sm text-muted">Загрузка настроек…</p>}
      {error && <p role="alert" className="text-sm text-bad">{error.message}</p>}
      {data && (
        <>
          {!data.provider && <p className="text-sm text-muted">Сейчас действуют настройки сервера.</p>}
          <fieldset disabled={!superAdmin || check.isPending} className="flex flex-col gap-2">
            <legend className="sr-only">Провайдер генерации изображений</legend>
            <label className="flex items-start gap-3 rounded-lg border border-line p-3">
              <input
                type="radio"
                name="image-provider"
                checked={selected === "comfyui"}
                onChange={() => setChoice("comfyui")}
                className="mt-1"
              />
              <span>
                <span className="block text-sm font-semibold text-ink">Локальная генерация</span>
                <span className="block text-sm text-muted">ComfyUI</span>
              </span>
            </label>
            <label className="flex items-start gap-3 rounded-lg border border-line p-3">
              <input
                type="radio"
                name="image-provider"
                checked={selected === "gemini"}
                disabled={!data.gemini_configured}
                onChange={() => setChoice("gemini")}
                className="mt-1"
              />
              <span>
                <span className="block text-sm font-semibold text-ink">Облачная генерация · Gemini</span>
                <span className="block text-sm text-muted">{data.gemini_model}</span>
              </span>
            </label>
          </fieldset>
          {!data.gemini_configured && (
            <p className="text-sm text-warn">
              Для Gemini укажите <code>GEMINI_API_KEY</code> в серверном <code>.env</code> и перезапустите приложение.
            </p>
          )}
          {superAdmin ? (
            <div className="flex flex-wrap items-start gap-3">
              <ActionButton
                primary
                disabled={
                  check.isPending || !selected || selected === data.provider || (selected === "gemini" && !data.gemini_configured)
                }
                done="Провайдер генерации сохранён"
                run={async () => {
                  const saved = await api<ImageGenerationOut>(endpoint, {
                    method: "PUT",
                    body: { provider: selected },
                  });
                  await qc.cancelQueries({ queryKey });
                  qc.setQueryData(queryKey, saved);
                  setChoice((current) => (current === selected ? null : current));
                }}
              >
                Сохранить
              </ActionButton>
              <button
                type="button"
                className="btn btn-outline-copper"
                aria-busy={check.isPending}
                disabled={!checkProvider || check.isPending || (checkProvider === "gemini" && !data.gemini_configured)}
                onClick={() => checkProvider && check.mutate(checkProvider)}
              >
                {check.isPending && <Spinner />}
                {check.isPending ? "Создаём тестовое изображение…" : selected ? "Проверить модель" : "Проверить модель по умолчанию"}
              </button>
            </div>
          ) : (
            <p className="text-sm text-muted">Провайдер меняет суперадминистратор.</p>
          )}
          {superAdmin && checkProvider === "gemini" && data.gemini_configured && (
            <p className="text-xs text-muted">Проверка создаёт одно изображение через Gemini. Запрос может быть платным.</p>
          )}
          {checkError && <p role="alert" className="text-sm text-bad">{checkError.message}</p>}
          {currentCheck && (
            <div className="flex flex-wrap items-center gap-4 rounded-lg border border-line p-3" role="status">
              <img
                src={currentCheck.preview}
                alt="Тестовое изображение"
                width={96}
                height={96}
                className="size-24 rounded-md object-cover"
              />
              <div className="min-w-0">
                <p className="text-sm font-semibold text-patina-hi">Изображение создано</p>
                <p className="break-words font-mono text-xs text-muted">{currentCheck.model}</p>
                <p className="text-xs text-muted">{(currentCheck.latency_ms / 1000).toLocaleString("ru-RU", { maximumFractionDigits: 2 })} с</p>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}
