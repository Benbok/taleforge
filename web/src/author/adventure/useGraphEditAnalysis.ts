import { useEffect, useRef, useState } from "react";

import { ApiError } from "../../lib/api";
import { authoring, newRequestKey } from "../../lib/authoring";
import type { GraphEditManualContext, GraphEditReply } from "../../lib/api.gen";
import {
  assistantSourceKey,
  buildApiSource,
  type AssistantSourceRef,
} from "./assistantSource";
import type { AdventureDocumentV2 } from "./adventureDocument";
import type { JsonEditScope } from "./adventureJsonEdit";
import type { ManualDecision } from "./graphEditDecisions";

const GRAPH_CHECK_MESSAGE = "Проверить связи выбранного узла.";
const GRAPH_MANUAL_MESSAGE = "Проверить ручные решения и показать изменения.";

export type GraphEditAnalysisErrorKind = "transport" | "revision" | "http";

export type GraphEditAnalysis =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "result"; reply: GraphEditReply }
  | { status: "error"; message: string; errorKind: GraphEditAnalysisErrorKind };

export type GraphEditManualBinding = {
  editorText: string;
  document: AdventureDocumentV2;
  sourceKey: string;
  nodeId: string;
  scope: JsonEditScope;
};

export type GraphEditManualState =
  | { status: "idle" }
  | { status: "checking" }
  | {
      status: "result";
      reply: GraphEditReply;
      decisions: ManualDecision[];
      binding: GraphEditManualBinding;
    }
  | { status: "error"; message: string; errorKind: GraphEditAnalysisErrorKind };

type InternalState =
  | { kind: "idle" }
  | { kind: "loading"; bindingToken: number; requestSeq: number }
  | { kind: "result"; bindingToken: number; requestSeq: number; reply: GraphEditReply }
  | {
      kind: "error";
      bindingToken: number;
      requestSeq: number;
      message: string;
      errorKind: GraphEditAnalysisErrorKind;
    };

type InternalManualState =
  | { kind: "idle" }
  | { kind: "checking"; bindingToken: number; requestSeq: number }
  | {
      kind: "result";
      bindingToken: number;
      requestSeq: number;
      reply: GraphEditReply;
      decisions: ManualDecision[];
      binding: GraphEditManualBinding;
    }
  | {
      kind: "error";
      bindingToken: number;
      requestSeq: number;
      message: string;
      errorKind: GraphEditAnalysisErrorKind;
    };

type Binding = {
  token: number;
  editorText: string;
  document: AdventureDocumentV2;
  sourceKey: string;
  nodeId: string;
  scope: JsonEditScope;
};

/**
 * Запрос анализа связей узла без ИИ и без записи.
 * Ответ привязан к монотонному отпечатку контекста: смена текста, документа,
 * источника, узла или области (в том числе A → B → A) навсегда делает старый
 * ответ недействующим. Размонтирование отменяет доставку ответа.
 */
export function useGraphEditAnalysis({
  editorText,
  document,
  source,
  nodeId,
  scope,
}: {
  editorText: string;
  document: AdventureDocumentV2;
  source: AssistantSourceRef;
  nodeId: string;
  scope: JsonEditScope;
}): {
  state: GraphEditAnalysis;
  check: () => Promise<void>;
  manualState: GraphEditManualState;
  checkManual: (decisions: ManualDecision[], expectedSnapshot: string) => Promise<void>;
  invalidateManual: () => void;
  clearManual: () => void;
} {
  const sourceKey = assistantSourceKey(source);
  const bindingRef = useRef<Binding | null>(null);
  if (!bindingRef.current) {
    bindingRef.current = { token: 0, editorText, document, sourceKey, nodeId, scope };
  } else if (
    bindingRef.current.editorText !== editorText ||
    bindingRef.current.document !== document ||
    bindingRef.current.sourceKey !== sourceKey ||
    bindingRef.current.nodeId !== nodeId ||
    bindingRef.current.scope !== scope
  ) {
    // Токен растёт на каждое изменение, поэтому возврат к прежнему значению
    // не оживляет ответ, выданный для предыдущего состояния.
    bindingRef.current = {
      token: bindingRef.current.token + 1,
      editorText,
      document,
      sourceKey,
      nodeId,
      scope,
    };
  }
  const bindingToken = bindingRef.current.token;

  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const latestSeqRef = useRef(0);
  const [internal, setInternal] = useState<InternalState>({ kind: "idle" });
  const manualSeqRef = useRef(0);
  const [manualInternal, setManualInternal] = useState<InternalManualState>({ kind: "idle" });
  const wasHiddenRef = useRef(false);

  useEffect(() => {
    function invalidateAll() {
      latestSeqRef.current += 1;
      manualSeqRef.current += 1;
      setInternal({ kind: "idle" });
      setManualInternal({ kind: "idle" });
    }
    function onVisibilityChange() {
      const hidden = window.document.visibilityState === "hidden" || window.document.hidden === true;
      if (hidden) {
        wasHiddenRef.current = true;
        invalidateAll();
      } else if (wasHiddenRef.current) {
        wasHiddenRef.current = false;
        invalidateAll();
      }
    }
    function onPageShow(event: PageTransitionEvent) {
      if (event.persisted || wasHiddenRef.current) {
        wasHiddenRef.current = false;
        invalidateAll();
      }
    }
    window.document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("pageshow", onPageShow);
    return () => {
      window.document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("pageshow", onPageShow);
    };
  }, []);

  function invalidateManual() {
    manualSeqRef.current += 1;
    setManualInternal({ kind: "idle" });
  }

  async function check() {
    manualSeqRef.current += 1;
    setManualInternal({ kind: "idle" });
    const requestId = newRequestKey();
    const requestSeq = latestSeqRef.current + 1;
    latestSeqRef.current = requestSeq;
    const requestBinding = bindingToken;
    setInternal({ kind: "loading", bindingToken: requestBinding, requestSeq });

    try {
      const reply = await authoring.askAdventureAssistant({
        source: buildApiSource(source, document),
        node_id: nodeId,
        message: GRAPH_CHECK_MESSAGE,
        history: [],
        graph_edit: { mode: "analyze", text: editorText, request_id: requestId },
      });
      if (!mountedRef.current || latestSeqRef.current !== requestSeq) return;
      const result = reply.graph_edit;
      if (!result) {
        setInternal({
          kind: "error",
          bindingToken: requestBinding,
          requestSeq,
          message: "Сервер не вернул результат проверки связей.",
          errorKind: "http",
        });
        return;
      }
      if (result.request_id !== requestId || result.node_id !== nodeId || reply.node_id !== nodeId) {
        setInternal({
          kind: "error",
          bindingToken: requestBinding,
          requestSeq,
          message: "Ответ сервера не соответствует запросу проверки связей. Повторите проверку.",
          errorKind: "http",
        });
        return;
      }
      setInternal({
        kind: "result",
        bindingToken: requestBinding,
        requestSeq,
        reply: result,
      });
    } catch (err) {
      if (!mountedRef.current || latestSeqRef.current !== requestSeq) return;
      if (err instanceof ApiError) {
        if (err.status === 409) {
          setInternal({
            kind: "error",
            bindingToken: requestBinding,
            requestSeq,
            message: `Ревизия устарела: ${err.message}`,
            errorKind: "revision",
          });
        } else {
          setInternal({
            kind: "error",
            bindingToken: requestBinding,
            requestSeq,
            message: err.message || `Ошибка сервера (${err.status}).`,
            errorKind: "http",
          });
        }
      } else {
        setInternal({
          kind: "error",
          bindingToken: requestBinding,
          requestSeq,
          message: "Не удалось связаться с сервером. Проверьте соединение и повторите проверку.",
          errorKind: "transport",
        });
      }
    }
  }

  async function checkManual(decisions: ManualDecision[], expectedSnapshot: string) {
    const requestId = newRequestKey();
    const requestSeq = manualSeqRef.current + 1;
    manualSeqRef.current = requestSeq;
    const requestBinding = bindingToken;
    const bindingSnapshot: GraphEditManualBinding = {
      editorText,
      document,
      sourceKey,
      nodeId,
      scope,
    };
    setManualInternal({ kind: "checking", bindingToken: requestBinding, requestSeq });

    try {
      const manualContext: GraphEditManualContext = {
        mode: "manual",
        text: editorText,
        request_id: requestId,
        expected_snapshot: expectedSnapshot,
        decisions,
      };
      const reply = await authoring.askAdventureAssistant({
        source: buildApiSource(source, document),
        node_id: nodeId,
        message: GRAPH_MANUAL_MESSAGE,
        history: [],
        graph_edit: manualContext,
      });
      if (!mountedRef.current || manualSeqRef.current !== requestSeq) return;
      const result = reply.graph_edit;
      if (!result) {
        setManualInternal({
          kind: "error",
          bindingToken: requestBinding,
          requestSeq,
          message: "Сервер не вернул результат проверки ручных решений.",
          errorKind: "http",
        });
        return;
      }
      const topRequestId = (reply as { request_id?: unknown }).request_id;
      if (
        (topRequestId !== undefined && topRequestId !== requestId) ||
        reply.node_id !== nodeId ||
        result.request_id !== requestId ||
        result.node_id !== nodeId ||
        result.snapshot !== expectedSnapshot
      ) {
        setManualInternal({
          kind: "error",
          bindingToken: requestBinding,
          requestSeq,
          message: "Ответ сервера не соответствует запросу проверки изменений. Повторите проверку.",
          errorKind: "http",
        });
        return;
      }
      setManualInternal({
        kind: "result",
        bindingToken: requestBinding,
        requestSeq,
        reply: result,
        decisions,
        binding: bindingSnapshot,
      });
    } catch (err) {
      if (!mountedRef.current || manualSeqRef.current !== requestSeq) return;
      if (err instanceof ApiError) {
        if (err.status === 409) {
          setManualInternal({
            kind: "error",
            bindingToken: requestBinding,
            requestSeq,
            message: `Ревизия устарела: ${err.message}`,
            errorKind: "revision",
          });
        } else {
          setManualInternal({
            kind: "error",
            bindingToken: requestBinding,
            requestSeq,
            message: err.message || `Ошибка сервера (${err.status}).`,
            errorKind: "http",
          });
        }
      } else {
        setManualInternal({
          kind: "error",
          bindingToken: requestBinding,
          requestSeq,
          message: "Не удалось связаться с сервером. Проверьте соединение и повторите проверку.",
          errorKind: "transport",
        });
      }
    }
  }

  const fresh =
    internal.kind !== "idle" &&
    internal.bindingToken === bindingToken &&
    internal.requestSeq === latestSeqRef.current;

  if (internal.kind === "idle" || !fresh) {
    return {
      state: { status: "idle" },
      check,
      manualState: manualStateFor(manualInternal, bindingToken, manualSeqRef.current),
      checkManual,
      invalidateManual,
      clearManual: invalidateManual,
    };
  }
  if (internal.kind === "loading") {
    return {
      state: { status: "loading" },
      check,
      manualState: manualStateFor(manualInternal, bindingToken, manualSeqRef.current),
      checkManual,
      invalidateManual,
      clearManual: invalidateManual,
    };
  }
  if (internal.kind === "result") {
    return {
      state: { status: "result", reply: internal.reply },
      check,
      manualState: manualStateFor(manualInternal, bindingToken, manualSeqRef.current),
      checkManual,
      invalidateManual,
      clearManual: invalidateManual,
    };
  }
  return {
    state: { status: "error", message: internal.message, errorKind: internal.errorKind },
    check,
    manualState: manualStateFor(manualInternal, bindingToken, manualSeqRef.current),
    checkManual,
    invalidateManual,
    clearManual: invalidateManual,
  };
}

function manualStateFor(
  internal: InternalManualState,
  bindingToken: number,
  latestSeq: number,
): GraphEditManualState {
  const fresh =
    internal.kind !== "idle" &&
    internal.bindingToken === bindingToken &&
    internal.requestSeq === latestSeq;
  if (internal.kind === "idle" || !fresh) return { status: "idle" };
  if (internal.kind === "checking") return { status: "checking" };
  if (internal.kind === "result") {
    return {
      status: "result",
      reply: internal.reply,
      decisions: internal.decisions,
      binding: internal.binding,
    };
  }
  return { status: "error", message: internal.message, errorKind: internal.errorKind };
}
