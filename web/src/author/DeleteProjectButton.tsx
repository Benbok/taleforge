import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";

import { authorKeys, authoring } from "../lib/authoring";
import { confirmAction } from "../stores/confirm";
import { toast } from "../stores/toasts";
import { clearUnsavedBackupAt, listUnsavedBackups } from "./adventure/unsavedBackup";

/**
 * Удаляет проект из Студии и каталога после явного подтверждения.
 * Сервер скрывает проект (архивирует запись), поэтому уже запущенные игры
 * продолжают работать; локальные несохранённые копии проекта очищаются.
 */
export default function DeleteProjectButton({
  projectId,
  title,
  redirectTo,
  unsaved = false,
  className = "",
}: {
  projectId: string;
  title: string;
  redirectTo?: string;
  unsaved?: boolean;
  className?: string;
}) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const remove = useMutation({
    mutationFn: () => authoring.archiveProject(projectId),
  });

  async function handleDelete() {
    await confirmAction({
      title: `Удалить проект «${title}»?`,
      description:
        "Проект исчезнет из Студии и каталога. Уже запущенные игры останутся доступны." +
        (unsaved ? " Несохранённые правки в редакторе будут потеряны." : ""),
      confirmLabel: "Удалить проект",
      danger: true,
      run: async () => {
        await remove.mutateAsync();
        for (const entry of listUnsavedBackups(projectId)) {
          clearUnsavedBackupAt(entry.key);
        }
        await client.invalidateQueries({ queryKey: authorKeys.projects });
        void client.invalidateQueries({ queryKey: ["worlds-catalog"] });
        client.removeQueries({ queryKey: ["author", projectId] });
        toast.ok("Проект удалён");
        if (redirectTo) navigate(redirectTo, { replace: true });
      },
    });
  }

  return (
    <button
      type="button"
      disabled={remove.isPending}
      onClick={() => void handleDelete()}
      className={`btn border-bad text-bad disabled:opacity-50 ${className}`.trim()}
    >
      {remove.isPending ? "Удаление…" : "Удалить проект"}
    </button>
  );
}
