import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { api } from "./lib/api";
import type { Theme } from "./lib/types";
import ConfirmDialog from "./components/ConfirmDialog";
import Toasts from "./components/Toasts";
import GamePage from "./pages/GamePage";
import CampaignHeroPage from "./pages/CampaignHeroPage";
import Home from "./pages/Home";
import LibraryHeroPage from "./pages/LibraryHeroPage";
import ManagePage from "./pages/ManagePage";
import AuthorProjectsPage from "./pages/AuthorProjectsPage";
import AuthorProjectPage from "./pages/AuthorProjectPage";
import AdventurePreviewPage from "./pages/AdventurePreviewPage";
import AdventureAssistantPage from "./pages/AdventureAssistantPage";
import { ADVENTURE_ASSISTANT_PATH } from "./author/adventure/adventureAssistantWindow";
import AdminPage from "./pages/AdminPage";
import ProfilePage from "./pages/ProfilePage";
import InvitePage from "./pages/InvitePage";
import Welcome from "./pages/Welcome";
import { useSession } from "./stores/session";
import ApplicationAudio from "./audio/ApplicationAudio";

const queries = new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: true } } });

export default function App() {
  const { ready, user, boot, setTheme } = useSession();

  useEffect(() => {
    void boot();
    api<Theme>("/api/theme").then(setTheme, () => undefined);
  }, [boot, setTheme]);

  if (!ready) return null;
  return (
    <QueryClientProvider client={queries}>
      <BrowserRouter>
        <ApplicationAudio />
        <Routes>
          <Route path="/" element={user ? <Home /> : <Welcome />} />
          <Route path="/invite/:token" element={<InvitePage />} />
          <Route path="/worlds/:worldId" element={<Navigate to="/?tab=worlds" replace />} />
          <Route path="/c/:id" element={user ? <GamePage /> : <Navigate to="/" replace />} />
          <Route path="/new" element={<Navigate to="/?tab=worlds" replace />} />
          <Route path="/games/new" element={<Navigate to="/?tab=worlds" replace />} />
          <Route path="/author" element={user ? <AuthorProjectsPage /> : <Navigate to="/" replace />} />
          <Route path="/author/adventure/preview" element={user ? <AdventurePreviewPage /> : <Navigate to="/" replace />} />
          <Route path={ADVENTURE_ASSISTANT_PATH} element={user ? <AdventureAssistantPage /> : <Navigate to="/" replace />} />
          <Route path="/author/adventure/:draftId" element={user ? <AdventurePreviewPage /> : <Navigate to="/" replace />} />
          <Route path="/author/:projectId" element={user ? <AuthorProjectPage /> : <Navigate to="/" replace />} />
          <Route path="/profile" element={user ? <ProfilePage /> : <Navigate to="/" replace />} />
          <Route path="/admin" element={user ? <AdminPage /> : <Navigate to="/" replace />} />
          <Route path="/c/:id/manage" element={user ? <ManagePage /> : <Navigate to="/" replace />} />
          <Route path="/c/:id/hero" element={user ? <CampaignHeroPage /> : <Navigate to="/" replace />} />
          <Route path="/heroes" element={<Navigate to="/?tab=heroes" replace />} />
          <Route path="/heroes/:hid" element={user ? <LibraryHeroPage /> : <Navigate to="/" replace />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </BrowserRouter>
      <Toasts />
      <ConfirmDialog />
    </QueryClientProvider>
  );
}
