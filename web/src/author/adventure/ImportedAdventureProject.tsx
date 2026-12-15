import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import CampaignCoverStudio, { campaignCoverKey } from "../../cabinet/CampaignCoverStudio";
import { api, ApiError } from "../../lib/api";
import {
  authoring,
  authorKeys,
  newRequestKey,
  type ProjectLaunchSettings,
} from "../../lib/authoring";
import { useSession } from "../../stores/session";
import DeleteProjectButton from "../DeleteProjectButton";
import AdventureGraphEditor from "./AdventureGraphEditor";
import { useAdventureNodePlaytest } from "./AdventureNodePlaytest";
import { validateAdventureDocument, type AdventureDocument } from "./adventureDocument";
import { formatNodeJson, hasJsonDrafts, type AdventureJsonDrafts } from "./adventureJsonEdit";
import type { GraphEditAnswersByNode } from "./graphEditDecisions";
import {
  clearUnsavedBackup,
  clearUnsavedBackupAt,
  listUnsavedBackups,
  readUnsavedBackupAt,
  sameDocument,
  unsavedBackupKey,
  unsavedSessionBackupKey,
  writeUnsavedBackupAt,
  type GraphEditBackupEntry,
  type UnsavedBackup,
} from "./unsavedBackup";

type ScenarioGameReceipt = {
  session_id: string;
  campaign_id: string;
  url: string;
};

type ProjectDocumentResponse = {
  id: string;
  revision: number;
  title: string;
  document: AdventureDocument;
};

function nodeJsonTextById(document: AdventureDocument, nodeId: string): string | null {
  if (!("adventure" in document) || !Array.isArray(document.adventure?.turns)) return null;
  for (const turn of document.adventure.turns) {
    const found = turn.nodes.find((item) => item.id === nodeId);
    if (found) return formatNodeJson(found);
  }
  return null;
}

function toBackupGraphEdits(answersByNode: GraphEditAnswersByNode): GraphEditBackupEntry[] {
  return Object.entries(answersByNode)
    .filter(([, entry]) => Object.keys(entry.answers).length > 0)
    .map(([nodeId, entry]) => ({ nodeId, text: entry.text, answers: entry.answers }));
}

function conflictRevisionOf(error: unknown): number | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  const detail = (error.data as { detail?: { current_revision?: unknown } } | undefined)?.detail;
  return typeof detail?.current_revision === "number" ? detail.current_revision : null;
}

type SaveValidationIssue = { path?: string; message: string };

function saveErrorIssues(error: unknown): SaveValidationIssue[] {
  if (!(error instanceof ApiError)) return [];
  const data = error.data as { detail?: unknown } | undefined;
  const detail = data?.detail;
  if (!detail) return [];
  if (Array.isArray(detail)) {
    const out: SaveValidationIssue[] = [];
    for (const item of detail) {
      if (!item || typeof item !== "object") continue;
      const record = item as { loc?: unknown; msg?: unknown };
      const message = typeof record.msg === "string" ? record.msg : null;
      if (!message) continue;
      const path = Array.isArray(record.loc)
        ? record.loc.map((part) => String(part)).join(".")
        : undefined;
      out.push({ path, message });
    }
    return out;
  }
  if (typeof detail !== "object") return [];
  const rawIssues = (detail as { issues?: unknown }).issues;
  if (!Array.isArray(rawIssues)) return [];
  const out: SaveValidationIssue[] = [];
  for (const item of rawIssues) {
    if (typeof item === "string" && item) {
      out.push({ message: item });
      continue;
    }
    if (!item || typeof item !== "object") continue;
    const record = item as { path?: unknown; message?: unknown };
    if (typeof record.message !== "string" || !record.message) continue;
    const path = typeof record.path === "string" && record.path ? record.path : undefined;
    out.push({ path, message: record.message });
  }
  return out;
}

export default function ImportedAdventureProject({ projectId }: { projectId: string }) {
  const ownerId = useSession((state) => state.user?.id);
  const client = useQueryClient();
  const navigate = useNavigate();
  const [collectSec, setCollectSec] = useState(120);
  const [votingSec, setVotingSec] = useState(60);
  const [rollSec, setRollSec] = useState(60);
  const [players, setPlayers] = useState(4);
  const [launchSettingsSaved, setLaunchSettingsSaved] = useState(false);
  const [launchSettingsError, setLaunchSettingsError] = useState<string | null>(null);
  const launchSettingsInitializedFor = useRef<string | null>(null);
  const launchSettingsTouched = useRef(false);
  const failedLaunchSettingsSignature = useRef<string | null>(null);
  const launchSettingsSaveTimer = useRef<number | null>(null);
  const [requestKey, setRequestKey] = useState(() => newRequestKey());
  const [editedDoc, setEditedDoc] = useState<AdventureDocument | null>(null);
  const [baseRevision, setBaseRevision] = useState<number | null>(null);
  const [backupOffers, setBackupOffers] = useState<Array<{ key: string; backup: UnsavedBackup }>>(
    () => listUnsavedBackups(projectId),
  );
  const [sessionBackupKey, setSessionBackupKey] = useState(() => unsavedSessionBackupKey(projectId, newRequestKey()));
  const [jsonDrafts, setJsonDrafts] = useState<AdventureJsonDrafts>({ nodes: [] });
  const [graphEdits, setGraphEdits] = useState<GraphEditAnswersByNode>({});
  const [backupWarning, setBackupWarning] = useState<string | null>(null);

  const queryKey = ["author", projectId, "adventure-document", ownerId] as const;
  const launchSettingsKey = ["author", projectId, "launch-settings", ownerId] as const;
  const coverEndpoint = `/api/author/projects/${projectId}/cover`;

  const launchSettingsQuery = useQuery({
    queryKey: launchSettingsKey,
    queryFn: () => authoring.getProjectLaunchSettings(projectId),
  });
  const launchSettings: ProjectLaunchSettings = {
    collect_duration_sec: collectSec,
    voting_duration_sec: votingSec,
    roll_duration_sec: rollSec,
    players,
  };
  const savedLaunchSettings = launchSettingsQuery.data;
  const launchSettingsReady = Boolean(
    savedLaunchSettings &&
      Number.isInteger(savedLaunchSettings.collect_duration_sec) &&
      savedLaunchSettings.collect_duration_sec >= 1 &&
      savedLaunchSettings.collect_duration_sec <= 3600 &&
      Number.isInteger(savedLaunchSettings.voting_duration_sec) &&
      savedLaunchSettings.voting_duration_sec >= 1 &&
      savedLaunchSettings.voting_duration_sec <= 3600 &&
      Number.isInteger(savedLaunchSettings.roll_duration_sec) &&
      savedLaunchSettings.roll_duration_sec >= 1 &&
      savedLaunchSettings.roll_duration_sec <= 3600 &&
      Number.isInteger(savedLaunchSettings.players) &&
      savedLaunchSettings.players >= 1 &&
      savedLaunchSettings.players <= 6,
  );
  const launchSettingsDirty = Boolean(
    launchSettingsReady &&
      savedLaunchSettings &&
      (savedLaunchSettings.collect_duration_sec !== collectSec ||
        savedLaunchSettings.voting_duration_sec !== votingSec ||
        savedLaunchSettings.roll_duration_sec !== rollSec ||
        savedLaunchSettings.players !== players),
  );
  const launchSettingsSignature = `${collectSec}:${votingSec}:${rollSec}:${players}`;
  const saveLaunchSettings = useMutation({
    mutationFn: (settings: ProjectLaunchSettings) =>
      authoring.updateProjectLaunchSettings(projectId, settings),
    onSuccess: (saved) => {
      failedLaunchSettingsSignature.current = null;
      client.setQueryData(launchSettingsKey, saved);
      setLaunchSettingsError(null);
      setLaunchSettingsSaved(true);
    },
    onError: (error, attempted) => {
      failedLaunchSettingsSignature.current = `${attempted.collect_duration_sec}:${attempted.voting_duration_sec}:${attempted.roll_duration_sec}:${attempted.players}`;
      setLaunchSettingsSaved(false);
      setLaunchSettingsError(
        error instanceof ApiError ? error.message : "Не удалось сохранить параметры тестовой партии.",
      );
    },
  });
  const saveLaunchSettingsMutate = saveLaunchSettings.mutate;
  const saveLaunchSettingsPending = saveLaunchSettings.isPending;

  useEffect(() => {
    launchSettingsInitializedFor.current = null;
    launchSettingsTouched.current = false;
    failedLaunchSettingsSignature.current = null;
    setCollectSec(120);
    setVotingSec(60);
    setRollSec(60);
    setPlayers(4);
    setLaunchSettingsSaved(false);
    setLaunchSettingsError(null);
  }, [projectId]);

  useEffect(() => {
    if (
      !launchSettingsReady ||
      !savedLaunchSettings ||
      launchSettingsInitializedFor.current === projectId ||
      launchSettingsTouched.current
    ) {
      return;
    }
    setCollectSec(savedLaunchSettings.collect_duration_sec);
    setVotingSec(savedLaunchSettings.voting_duration_sec);
    setRollSec(savedLaunchSettings.roll_duration_sec);
    setPlayers(savedLaunchSettings.players);
    launchSettingsInitializedFor.current = projectId;
  }, [projectId, savedLaunchSettings, launchSettingsReady]);

  useEffect(() => {
    if (
      !launchSettingsReady ||
      !savedLaunchSettings ||
      !launchSettingsDirty ||
      saveLaunchSettingsPending ||
      failedLaunchSettingsSignature.current === launchSettingsSignature
    ) {
      return;
    }
    const timeout = window.setTimeout(() => {
      launchSettingsSaveTimer.current = null;
      if (failedLaunchSettingsSignature.current === launchSettingsSignature) return;
      saveLaunchSettingsMutate({
        collect_duration_sec: collectSec,
        voting_duration_sec: votingSec,
        roll_duration_sec: rollSec,
        players,
      });
    }, 400);
    launchSettingsSaveTimer.current = timeout;
    return () => {
      window.clearTimeout(timeout);
      if (launchSettingsSaveTimer.current === timeout) launchSettingsSaveTimer.current = null;
    };
  }, [
    collectSec,
    votingSec,
    rollSec,
    players,
    savedLaunchSettings,
    launchSettingsDirty,
    launchSettingsReady,
    launchSettingsSignature,
    saveLaunchSettingsPending,
    saveLaunchSettingsMutate,
  ]);

  function changeLaunchSetting(
    setter: (value: number) => void,
    raw: string,
    min: number,
    max: number,
  ) {
    const parsed = Number(raw);
    const next = Number.isFinite(parsed) ? Math.min(max, Math.max(min, Math.trunc(parsed))) : min;
    launchSettingsTouched.current = true;
    failedLaunchSettingsSignature.current = null;
    setter(next);
    setLaunchSettingsSaved(false);
    setLaunchSettingsError(null);
  }

  function commitLaunchSettings() {
    if (!launchSettingsReady || !launchSettingsDirty || saveLaunchSettings.isPending) return;
    if (launchSettingsSaveTimer.current !== null) {
      window.clearTimeout(launchSettingsSaveTimer.current);
      launchSettingsSaveTimer.current = null;
    }
    failedLaunchSettingsSignature.current = null;
    saveLaunchSettings.mutate(launchSettings);
  }

  function retryLaunchSettings() {
    if (!launchSettingsReady || saveLaunchSettings.isPending) return;
    if (launchSettingsSaveTimer.current !== null) {
      window.clearTimeout(launchSettingsSaveTimer.current);
      launchSettingsSaveTimer.current = null;
    }
    failedLaunchSettingsSignature.current = null;
    saveLaunchSettings.mutate(launchSettings);
  }

  const source = useQuery({
    queryKey,
    queryFn: () => api<ProjectDocumentResponse>(`/api/author/projects/${projectId}/adventure-document`),
  });

  const activeDoc = editedDoc ?? source.data?.document ?? null;
  const playtest = useAdventureNodePlaytest(projectId, activeDoc);
  const activeRevision = baseRevision ?? source.data?.revision ?? 1;
  const isDirty = useMemo(() => Boolean(editedDoc && source.data
    && !sameDocument(editedDoc, source.data.document)), [editedDoc, source.data]);
  const hasRawJson = hasJsonDrafts(jsonDrafts);
  const backupGraphEdits = useMemo(() => toBackupGraphEdits(graphEdits), [graphEdits]);
  const hasGraphEdits = backupGraphEdits.length > 0;
  const hasUnsavedChanges = isDirty || hasRawJson || hasGraphEdits;
  const docIssues = useMemo(() => activeDoc ? validateAdventureDocument(activeDoc) : [], [activeDoc]);
  // Копия пригодна к предложению, только если в ней есть что-то отличное от
  // текущей серверной ревизии. Непринятая копия остаётся в списке, пока автор
  // явно не выберет «Восстановить» или «Отклонить».
  const restorableOffers = useMemo(
    () => backupOffers.filter(({ backup }) => source.data && (
      (backup.jsonDrafts && hasJsonDrafts(backup.jsonDrafts)) ||
      (backup.graphEdits && backup.graphEdits.length > 0) ||
      !sameDocument(backup.document, source.data.document)
    )),
    [backupOffers, source.data],
  );
  const restorableBackup = restorableOffers[0]?.backup ?? null;

  const issueCount = docIssues.length;

  const save = useMutation({
    mutationFn: ({ revision, document }: { revision: number; document: AdventureDocument }) =>
      api<ProjectDocumentResponse>(`/api/author/projects/${projectId}/adventure-document`, {
        method: "PUT",
        body: { expected_revision: revision, document },
      }),
    onSuccess: (saved, submitted) => {
      setBaseRevision(saved.revision);
      setEditedDoc((current) => (current === submitted.document ? null : current));
      client.setQueryData(queryKey, saved);
      void client.invalidateQueries({ queryKey: authorKeys.project(projectId, "summary") });
      void client.invalidateQueries({ queryKey: authorKeys.projects });
      void client.invalidateQueries({ queryKey: campaignCoverKey(coverEndpoint) });
    },
  });

  // Checkpoint on commit: in-app navigation can unmount us without beforeunload.
  useLayoutEffect(() => {
    if (!activeDoc || !source.data) return;
    if (hasUnsavedChanges) {
      // Пока автор не решил судьбу старой копии, свежие правки пишутся в
      // отдельную копию сессии: старый снимок остаётся нетронутым.
      const hasPendingOffer = restorableOffers.length > 0;
      if (!hasPendingOffer) clearUnsavedBackupAt(sessionBackupKey);
      const result = writeUnsavedBackupAt(
        hasPendingOffer ? sessionBackupKey : unsavedBackupKey(projectId),
        projectId,
        {
          baseRevision: activeRevision,
          document: activeDoc,
          jsonDrafts: hasRawJson ? jsonDrafts : undefined,
          graphEdits: hasGraphEdits ? backupGraphEdits : undefined,
        },
      );
      setBackupWarning(result.ok ? null : result.message);
    } else {
      setBackupWarning(null);
      clearUnsavedBackupAt(sessionBackupKey);
      if (restorableOffers.length === 0) {
        clearUnsavedBackup(projectId);
      }
    }
  }, [
    activeDoc,
    source.data,
    activeRevision,
    projectId,
    hasUnsavedChanges,
    hasRawJson,
    jsonDrafts,
    hasGraphEdits,
    backupGraphEdits,
    restorableOffers,
    sessionBackupKey,
  ]);

  useLayoutEffect(() => {
    if (!hasUnsavedChanges) return;
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [hasUnsavedChanges]);

  // Решение принимается автором явно и только для показанной копии: её запись
  // удаляется, а остальные предложения (если есть) ждут своей очереди.
  function resolveBackupOffer(restore: boolean) {
    const offer = restorableOffers[0];
    if (!offer) return;
    let currentOffer: { key: string; backup: UnsavedBackup } | undefined;
    if (restore && hasUnsavedChanges && activeDoc) {
      const result = writeUnsavedBackupAt(sessionBackupKey, projectId, {
        baseRevision: activeRevision,
        document: activeDoc,
        jsonDrafts: hasRawJson ? jsonDrafts : undefined,
        graphEdits: hasGraphEdits ? backupGraphEdits : undefined,
      });
      const checkpoint = result.ok ? readUnsavedBackupAt(sessionBackupKey, projectId) : null;
      if (!checkpoint) {
        setBackupWarning(result.ok ? "Не удалось прочитать копию текущих правок." : result.message);
        return;
      }
      currentOffer = { key: sessionBackupKey, backup: checkpoint };
      setSessionBackupKey(unsavedSessionBackupKey(projectId, newRequestKey()));
    }
    clearUnsavedBackupAt(offer.key);
    setBackupOffers((current) => [
      ...current.filter((item) => item.key !== offer.key),
      ...(currentOffer ? [currentOffer] : []),
    ]);
    if (!restore) return;
    const record = offer.backup;
    const restoredDoc = sameDocument(record.document, source.data?.document)
      ? null
      : record.document;
    const targetDoc = restoredDoc ?? source.data?.document;
    const restoredDrafts = record.jsonDrafts ?? { nodes: [] };
    const restoredGraphEdits: GraphEditAnswersByNode = {};
    if (record.graphEdits && targetDoc) {
      for (const entry of record.graphEdits) {
        const draftNode = restoredDrafts.nodes.find((item) => item.id === entry.nodeId);
        const expectedText = draftNode ? draftNode.text : nodeJsonTextById(targetDoc, entry.nodeId);
        if (expectedText !== null && entry.text === expectedText) {
          restoredGraphEdits[entry.nodeId] = { text: entry.text, answers: entry.answers };
        }
      }
    }
    setBaseRevision(record.baseRevision);
    setEditedDoc(restoredDoc);
    setJsonDrafts(restoredDrafts);
    setGraphEdits(restoredGraphEdits);
  }

  function restoreBackup() {
    resolveBackupOffer(true);
  }

  function discardBackup() {
    resolveBackupOffer(false);
  }

  const saveTitle =
    issueCount > 0
      ? `Нельзя сохранить: ошибок графа — ${issueCount}`
      : !isDirty
        ? "Нет изменений с последней сохранённой ревизии"
        : "Сохранить новую ревизию";
  const saveBlockedReason = save.isPending
    ? "Идёт сохранение — правки, сделанные сейчас, попадут в следующую ревизию."
    : issueCount > 0
      ? `Сохранение заблокировано: ${issueCount} ${
          issueCount === 1 ? "ошибка" : issueCount < 5 ? "ошибки" : "ошибок"
        } графа. Список — в красной плашке над графом.`
      : !isDirty
        ? "Изменений нет: правьте граф, чтобы сохранить новую ревизию."
        : null;

  const launch = useMutation({
    mutationFn: () =>
      api<ScenarioGameReceipt>(`/api/author/projects/${projectId}/scenario-games`, {
        body: {
          request_key: requestKey,
          collect_duration_sec: collectSec,
          voting_duration_sec: votingSec,
          roll_duration_sec: rollSec,
          players,
        },
      }),
    onSuccess: (receipt) => {
      setRequestKey(newRequestKey());
      navigate(`/c/${receipt.campaign_id}/manage`);
    },
  });

  const launchError =
    launch.error instanceof ApiError
      ? launch.error.message
      : launch.error
        ? "Не удалось создать тестовую игру."
        : null;

  const conflictRev = conflictRevisionOf(save.error);
  const saveIssues = saveErrorIssues(save.error);

  return (
    <main className="mx-auto flex w-full max-w-7xl flex-col gap-4 p-4 sm:p-6">
      {source.isPending && (
        <p role="status" className="text-sm text-muted">
          Загружаем приключение…
        </p>
      )}
      {source.isError && (
        <div role="alert" className="flex items-center gap-3 text-sm text-bad">
          Не удалось открыть приключение.
          <button type="button" onClick={() => void source.refetch()} className="btn px-3 py-2">
            Повторить
          </button>
        </div>
      )}
      {activeDoc && source.data && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-sm text-muted">
              Проект из JSON · Исходная ревизия {activeRevision}
              {hasUnsavedChanges ? " · Есть несохранённые правки" : ""}
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <a
                download="adventure.json"
                href={`data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(activeDoc, null, 2))}`}
                className="btn px-4 py-2"
              >
                Скачать JSON
              </a>
              <button
                type="button"
                disabled={!isDirty || docIssues.length > 0 || save.isPending}
                onClick={() => save.mutate({ revision: activeRevision, document: activeDoc })}
                title={saveTitle}
                className="btn btn-primary px-4 py-2 disabled:opacity-50"
              >
                {save.isPending ? "Сохраняем…" : "Сохранить ревизию"}
              </button>
              <button
                type="button"
                disabled={launch.isPending || hasUnsavedChanges || launchSettingsQuery.isPending}
                onClick={() => launch.mutate()}
                className="btn btn-primary px-4 py-2 disabled:opacity-50"
                title={
                  hasUnsavedChanges
                    ? "Сначала примените и сохраните правки, чтобы запустить обновлённую ревизию"
                    : launchSettingsQuery.isPending
                      ? "Загружаем сохранённые параметры партии"
                      : undefined
                }
              >
                {launch.isPending ? "Создаём игру…" : "Тестовая игра"}
              </button>
              <DeleteProjectButton
                projectId={projectId}
                title={source.data.title}
                redirectTo="/author"
                unsaved={hasUnsavedChanges}
                className="px-4 py-2"
              />
            </div>
          </div>

          {restorableBackup && (() => {
            const hasRestoredJson = Boolean(restorableBackup.jsonDrafts && hasJsonDrafts(restorableBackup.jsonDrafts));
            const hasRestoredGraphEdits = Boolean(restorableBackup.graphEdits && restorableBackup.graphEdits.length > 0);
            const recoveredParts = [
              hasRestoredJson ? "черновики JSON" : null,
              hasRestoredGraphEdits ? "ответы проверки связей" : null,
            ].filter(Boolean);
            return (
              <div
                role="status"
                className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent/50 bg-accent/10 p-3 text-sm text-ink"
              >
                <span>
                  Найдены несохранённые правки от{" "}
                  <strong>{new Date(restorableBackup.savedAt).toLocaleString("ru-RU")}</strong> (на основе
                  ревизии {restorableBackup.baseRevision}
                  {recoveredParts.length > 0 ? `, включая ${recoveredParts.join(" и ")}` : ""}
                  ) — их не отправили на сервер.
                  {hasUnsavedChanges && " Текущие правки хранятся отдельно и не заменяют эту копию."}
                  {hasRestoredGraphEdits && " Проверку связей после восстановления нужно запустить заново."}
                </span>
                <span className="flex flex-wrap items-center gap-2">
                  <button type="button" onClick={restoreBackup} className="btn btn-primary px-3 py-1 text-xs">
                    Восстановить
                  </button>
                  <button type="button" onClick={discardBackup} className="btn px-3 py-1 text-xs">
                    Отклонить
                  </button>
                </span>
              </div>
            );
          })()}

          {hasUnsavedChanges && backupWarning && (
            <p role="alert" className="rounded-xl border border-bad/40 bg-ember-bg p-3 text-xs text-bad">
              {backupWarning}
            </p>
          )}

          {hasRawJson && (
            <p role="status" className="text-xs text-muted">
              Есть неприменённый черновик JSON. В ревизию попадут только правки после «Применить JSON».
            </p>
          )}
          {saveBlockedReason && (
            <p role="status" className="text-xs text-muted">
              {saveBlockedReason}
              {issueCount > 0 && (
                <>
                  {" "}
                  Первая: <code className="text-ink-2">{docIssues[0].path}</code> — {docIssues[0].message}
                  {issueCount > 1 ? ` (всего ${issueCount})` : ""}
                </>
              )}
            </p>
          )}

          {save.error && (
            <div role="alert" className="flex flex-col gap-2 rounded-xl border border-bad/40 bg-ember-bg p-3 text-sm text-bad">
              <div className="flex flex-wrap items-center gap-3">
                <span>
                  {save.error instanceof ApiError ? save.error.message : "Не удалось сохранить ревизию."}
                  {conflictRev !== null ? ` (Сохранена ревизия ${conflictRev})` : ""}
                </span>
                {conflictRev !== null && (
                  <button
                    type="button"
                    onClick={async () => {
                      const fresh = await source.refetch();
                      if (fresh.isSuccess && fresh.data) {
                        setBaseRevision(fresh.data.revision);
                        setEditedDoc(null);
                        save.reset();
                      }
                    }}
                    className="btn px-3 py-1 text-xs text-ink"
                  >
                    Загрузить ревизию {conflictRev} вместо применённых правок
                  </button>
                )}
              </div>
              {saveIssues.length > 0 && (
                <ul className="space-y-0.5 text-xs">
                  {saveIssues.slice(0, 12).map((issue, idx) => (
                    <li key={`${issue.path ?? ""}:${idx}`} className="break-words">
                      {issue.path && (
                        <>
                          <code className="break-all">{issue.path}</code> —{" "}
                        </>
                      )}
                      {issue.message}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {save.isSuccess && !isDirty && (
            <p role="status" className="text-sm text-ink-2">
              Сохранена новая ревизия {activeRevision}.
            </p>
          )}

          <section
            className="card grid gap-3 p-4 sm:grid-cols-4"
            aria-label="Параметры тестовой партии"
          >
            <label className="flex flex-col gap-1 text-xs text-muted">
              Сбор заявок (сек)
              <input
                type="number"
                min={1}
                max={3600}
                value={collectSec}
                onChange={(e) => changeLaunchSetting(setCollectSec, e.target.value, 1, 3600)}
                onBlur={commitLaunchSettings}
                disabled={launchSettingsQuery.isPending}
                className="input px-2.5 py-1.5 text-sm text-ink disabled:opacity-50"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted">
              Голосование (сек)
              <input
                type="number"
                min={1}
                max={3600}
                value={votingSec}
                onChange={(e) => changeLaunchSetting(setVotingSec, e.target.value, 1, 3600)}
                onBlur={commitLaunchSettings}
                disabled={launchSettingsQuery.isPending}
                className="input px-2.5 py-1.5 text-sm text-ink disabled:opacity-50"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted">
              Бросок (сек)
              <input
                type="number"
                min={1}
                max={3600}
                value={rollSec}
                onChange={(e) => changeLaunchSetting(setRollSec, e.target.value, 1, 3600)}
                onBlur={commitLaunchSettings}
                disabled={launchSettingsQuery.isPending}
                className="input px-2.5 py-1.5 text-sm text-ink disabled:opacity-50"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted">
              Мест игроков
              <input
                type="number"
                min={1}
                max={6}
                value={players}
                onChange={(e) => changeLaunchSetting(setPlayers, e.target.value, 1, 6)}
                onBlur={commitLaunchSettings}
                disabled={launchSettingsQuery.isPending}
                className="input px-2.5 py-1.5 text-sm text-ink disabled:opacity-50"
              />
            </label>
            {saveLaunchSettingsPending && (
              <p role="status" className="text-xs text-muted sm:col-span-4">
                Сохраняем параметры…
              </p>
            )}
            {!saveLaunchSettingsPending && launchSettingsError && (
              <div
                role="alert"
                className="flex flex-wrap items-center gap-2 text-xs text-bad sm:col-span-4"
              >
                <span>Не удалось сохранить параметры: {launchSettingsError}</span>
                <button
                  type="button"
                  onClick={retryLaunchSettings}
                  className="btn px-2.5 py-1 text-xs"
                >
                  Повторить
                </button>
              </div>
            )}
            {!saveLaunchSettingsPending &&
              !launchSettingsError &&
              launchSettingsSaved &&
              !launchSettingsDirty && (
                <p role="status" className="text-xs text-muted sm:col-span-4">
                  Параметры сохранены.
                </p>
              )}
          </section>
          {launchError && (
            <p role="alert" className="text-sm text-bad">
              {launchError}
            </p>
          )}
          <CampaignCoverStudio
            key={coverEndpoint}
            endpoint={coverEndpoint}
            name={source.data.title}
            unsaved={hasUnsavedChanges || save.isPending}
            scope="world"
          />
          <AdventureGraphEditor
            document={activeDoc}
            assistantSource={{ kind: "project", projectId, baseRevision: activeRevision }}
            historyDocId={source.data.id}
            playtest={playtest}
            jsonDraftState={{ drafts: jsonDrafts, onChange: (next) => {
              if (!hasUnsavedChanges && hasJsonDrafts(next)) setBaseRevision(source.data.revision);
              setJsonDrafts(next);
            } }}
            graphEditAnswersState={{ answersByNode: graphEdits, onChange: (next) => {
              if (!hasUnsavedChanges && Object.keys(next).length > 0) setBaseRevision(source.data.revision);
              setGraphEdits(next);
            } }}
            onChange={(next) => {
              if (!save.isPending) save.reset();
              if (!hasUnsavedChanges) setBaseRevision(source.data.revision);
              setEditedDoc(next);
            }}
          />
        </>
      )}
    </main>
  );
}
