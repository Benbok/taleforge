import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { GraphEditPreview } from "../../lib/api.gen";
import GraphEditProposal from "./GraphEditProposal";

afterEach(cleanup);

const preview: GraphEditPreview = {
  author: [{ path: "title", kind: "changed", before: "Договор", after: "Просьба" }],
  links: [{
    path: "adventure.transitions[id=t_refuse]", entity_id: "t_refuse", kind: "changed",
    before: { to_node_id: "old_ending" }, after: { to_node_id: "new_ending" },
  }],
  total: [{ path: "title", kind: "changed", before: "Договор", after: "Просьба" }],
};

it("shows the checked groups and only applies a whole current proposal once", () => {
  const apply = vi.fn(() => true);
  const cancel = vi.fn();
  const ui = render(<GraphEditProposal preview={preview} blockedReason="Открыт черновик документа"
    onApply={apply} onCancel={cancel} />);
  const region = screen.getByRole("region", { name: "Предпросмотр правки графа" });
  expect(within(region).getByText("Ваша правка")).toBeTruthy();
  expect(within(region).getByText("Изменения связей")).toBeTruthy();
  expect(within(region).getByText("Общий итог")).toBeTruthy();
  expect(within(region).getByText(/old_ending/)).toBeTruthy();
  expect(within(region).getByText(/new_ending/)).toBeTruthy();
  expect(within(region).getByRole("status").textContent).toContain("Открыт черновик документа");
  const button = () => within(region).getByRole("button", { name: "Применить всё" });
  fireEvent.click(button());
  expect(apply).not.toHaveBeenCalled();
  ui.rerender(<GraphEditProposal preview={preview} onApply={apply} onCancel={cancel} />);
  expect(apply).not.toHaveBeenCalled();
  fireEvent.click(button());
  fireEvent.click(button());
  expect(apply).toHaveBeenCalledTimes(1);
});

it("shows deletion consequences, typed decisions and server questions", () => {
  const previewWithDeletions: GraphEditPreview = {
    author: [],
    links: [{
      path: "adventure.transitions[id=t_old]",
      entity_id: "t_old",
      kind: "removed",
      before: { id: "t_old", from_node_id: "n1", to_node_id: "n2" },
      after: null,
    }],
    total: [{
      path: "adventure.transitions[id=t_old]",
      entity_id: "t_old",
      kind: "changed",
      before: { id: "t_old" },
      after: null,
    }],
  };
  render(
    <GraphEditProposal
      preview={previewWithDeletions}
      decisions={[{
        kind: "remove_transition",
        conflict_key: "scene:n1:transition:t_old:x",
        expected: {
          from_node_id: "n1",
          to_node_id: "n2",
          trigger: { kind: "approach", approach_id: "ap_old", outcome: "success" },
        },
      }]}
      questions={[{
        key: "q:missing_transition",
        code: "missing_transition",
        message: "Куда должен вести новый способ?",
        action: "add_transition",
      }]}
      onApply={() => false}
      onCancel={() => {}}
    />,
  );
  const region = screen.getByRole("region", { name: "Предпросмотр правки графа" });
  expect(within(region).getAllByText(/Последствие удаления/).length).toBeGreaterThan(0);
  expect(within(region).getByText("Решения")).toBeTruthy();
  expect(within(region).getByText(/Удалить переход/)).toBeTruthy();
  expect(within(region).getByText("Вопросы")).toBeTruthy();
  expect(within(region).getByText(/Куда должен вести новый способ/)).toBeTruthy();
});

it("keeps apply and cancel accessible when collapsed and has no modal dialog", () => {
  const apply = vi.fn(() => true);
  const cancel = vi.fn();
  render(<GraphEditProposal preview={preview} onApply={apply} onCancel={cancel} />);
  expect(screen.queryByRole("dialog")).toBeNull();

  const region = screen.getByRole("region", { name: "Предпросмотр правки графа" });
  const toggle = within(region).getByRole("button", { name: "Свернуть предпросмотр" });
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  const detailsId = toggle.getAttribute("aria-controls");
  expect(detailsId).toBeTruthy();

  toggle.focus();
  fireEvent.click(toggle);
  expect(toggle.textContent).toBe("Развернуть предпросмотр");
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  expect(document.activeElement).toBe(toggle);
  expect(document.getElementById(detailsId!)?.hidden).toBe(true);

  const applyButton = within(region).getByRole("button", { name: "Применить всё" });
  const cancelButton = within(region).getByRole("button", { name: "Закрыть предпросмотр" });
  expect(applyButton).toBeTruthy();
  expect(cancelButton).toBeTruthy();
  fireEvent.click(applyButton);
  expect(apply).toHaveBeenCalledTimes(1);
});
