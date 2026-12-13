import { useEffect } from "react";
import {
  ADVENTURE_ASSISTANT_HOST,
  ADVENTURE_ASSISTANT_READY,
} from "../author/adventure/adventureAssistantWindow";

export default function AdventureAssistantPage() {
  useEffect(() => {
    const previousTitle = document.title;
    document.title = "Обсуждение узла · TaleForge";
    window.opener?.postMessage(ADVENTURE_ASSISTANT_READY, window.location.origin);
    return () => { document.title = previousTitle; };
  }, []);

  return (
    <main className="mx-auto w-full max-w-4xl px-3 py-4 sm:px-6 sm:py-6">
      <div id={ADVENTURE_ASSISTANT_HOST} className="peer" />
      <p className="card hidden p-5 text-sm text-muted peer-empty:block">
        Откройте обсуждение через кнопку «Обсудить узел» в редакторе приключения.
      </p>
    </main>
  );
}
