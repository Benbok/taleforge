import ImportedAdventureProject from "./adventure/ImportedAdventureProject";

export default function AuthorWorkspace({ projectId }: { projectId: string }) {
  return <ImportedAdventureProject key={projectId} projectId={projectId} />;
}
