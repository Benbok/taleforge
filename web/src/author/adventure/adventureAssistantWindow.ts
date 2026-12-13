import { useEffect, useRef, useState } from "react";

export const ADVENTURE_ASSISTANT_PATH = "/author/adventure/discuss";
export const ADVENTURE_ASSISTANT_HOST = "adventure-assistant-host";
export const ADVENTURE_ASSISTANT_READY = "taleforge:adventure-assistant-ready";

export function useAdventureAssistantWindow() {
  const tabRef = useRef<Window | null>(null);
  const [host, setHost] = useState<HTMLElement | null>(null);
  const [blocked, setBlocked] = useState(false);

  useEffect(() => {
    function connect(event: MessageEvent) {
      const tab = tabRef.current;
      if (!tab || event.source !== tab || event.origin !== window.location.origin
        || event.data !== ADVENTURE_ASSISTANT_READY) return;
      try {
        if (tab.location.pathname === ADVENTURE_ASSISTANT_PATH) {
          setHost(tab.document.getElementById(ADVENTURE_ASSISTANT_HOST));
        }
      } catch {
        // The tab can navigate away between posting the message and handling it.
        setHost(null);
      }
    }

    window.addEventListener("message", connect);
    return () => {
      window.removeEventListener("message", connect);
      tabRef.current?.close();
      tabRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!host) return;
    const checkTab = window.setInterval(() => {
      if (tabRef.current?.closed) {
        tabRef.current = null;
        setHost(null);
      }
    }, 500);
    return () => window.clearInterval(checkTab);
  }, [host]);

  function open() {
    const tab = tabRef.current;
    if (tab && !tab.closed) {
      if (!host || host.isConnected) {
        tab.focus();
        return;
      }
      tab.close();
    }
    setHost(null);
    tabRef.current = window.open(ADVENTURE_ASSISTANT_PATH, "_blank");
    setBlocked(!tabRef.current);
  }

  function close() {
    tabRef.current?.close();
    tabRef.current = null;
    setHost(null);
  }

  return { host, blocked, open, close };
}
