import React from "react";
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";

import DashboardPage from "@/app/dashboard/page";
import { StatusIndicator } from "@/components/common/StatusIndicator";
import * as api from "@/lib/api";

const router = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));
vi.mock("@/lib/api");

const mocked = vi.mocked(api);

function doc(id: string, status: api.DocumentStatus, extra: Partial<api.DocumentItem> = {}): api.DocumentItem {
  return {
    id,
    user_id: "u",
    title: id,
    original_filename: `${id}.pdf`,
    file_type: "pdf",
    file_size: 10,
    storage_path: "",
    status,
    page_count: 0,
    chunk_count: 0,
    created_at: "2026-01-01T00:00:00Z",
    ...extra,
  };
}

async function tick(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function openDashboard() {
  render(<DashboardPage />);
  await tick();
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.resetAllMocks();
  mocked.getAuthToken.mockReturnValue("token");
  mocked.getCurrentUser.mockResolvedValue({
    id: "u",
    email: "user@example.com",
    is_active: true,
    is_superuser: false,
    created_at: "",
  });
  mocked.getDocumentsList.mockResolvedValue([]);
  mocked.getConversationsList.mockResolvedValue([]);
});

afterEach(() => {
  vi.useRealTimers();
});

describe("document status", () => {
  it("shows a queued document as queued, not failed", () => {
    render(<StatusIndicator status="QUEUED" />);
    expect(screen.getByRole("status")).toHaveTextContent("Queued");
  });

  it("follows a queued document until it is ready", async () => {
    mocked.getDocumentsList.mockResolvedValue([doc("contract", "QUEUED")]);
    mocked.getDocumentStatus.mockResolvedValue({ status: "READY", page_count: 3, chunk_count: 7 });
    await openDashboard();
    fireEvent.click(screen.getByText(/Manage Docs/));
    await tick(3000);
    expect(screen.getByText("Ready")).toBeInTheDocument();
  });

  it("says why a document failed", async () => {
    mocked.getDocumentsList.mockResolvedValue([
      doc("scan", "FAILED", { error_message: "No readable text was found in this document." }),
    ]);
    await openDashboard();
    fireEvent.click(screen.getByText(/Manage Docs/));
    expect(screen.getByText("No readable text was found in this document.")).toBeInTheDocument();
  });

  it("lets the user retry a failed document", async () => {
    mocked.getDocumentsList.mockResolvedValue([doc("scan", "FAILED"), doc("fine", "READY")]);
    mocked.retryDocument.mockResolvedValue(doc("scan", "QUEUED"));
    await openDashboard();
    fireEvent.click(screen.getByText(/Manage Docs/));
    expect(screen.queryByLabelText("Retry fine.pdf")).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Retry scan.pdf"));
    await tick();
    expect(mocked.retryDocument).toHaveBeenCalledWith("scan");
    expect(screen.getByText("Queued")).toBeInTheDocument();
  });

  it("does not bring back a document deleted while a status check was running", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    mocked.getDocumentsList.mockResolvedValue([doc("gone", "PROCESSING"), doc("kept", "PROCESSING")]);
    let finishCheck = () => {};
    mocked.getDocumentStatus.mockImplementation(
      () => new Promise((resolve) => {
        const previous = finishCheck;
        finishCheck = () => {
          previous();
          resolve({ status: "READY", page_count: 1, chunk_count: 1 });
        };
      })
    );
    await openDashboard();
    fireEvent.click(screen.getByText(/Manage Docs/));
    await tick(2600);
    fireEvent.click(screen.getAllByLabelText("Delete gone.pdf")[0]);
    await tick();
    await act(async () => finishCheck());
    expect(screen.queryAllByText("gone.pdf")).toHaveLength(0);
    expect(screen.getAllByText("kept.pdf").length).toBeGreaterThan(0);
  });
});

describe("chat", () => {
  it("tells the server when no documents are selected", async () => {
    mocked.getDocumentsList.mockResolvedValue([doc("contract", "READY")]);
    mocked.sendChatMessage.mockResolvedValue({
      id: "m", conversation_id: "c", role: "assistant", content: "Answer", citations: [], created_at: "",
    });
    await openDashboard();
    fireEvent.change(screen.getByLabelText("Chat query input"), { target: { value: "Question" } });
    fireEvent.click(screen.getByLabelText("Send query"));
    await tick();
    expect(mocked.sendChatMessage).toHaveBeenCalledWith("Question", undefined, []);
  });

  async function ask(question: string) {
    fireEvent.change(screen.getByLabelText("Chat query input"), { target: { value: question } });
    fireEvent.click(screen.getByLabelText("Send query"));
    await tick();
  }

  function reply(conversationId: string, content: string): api.Message {
    return { id: content, conversation_id: conversationId, role: "assistant", content, citations: [], created_at: "" };
  }

  function conversation(id: string, messages: api.Message[] = []): api.Conversation {
    return { id, user_id: "u", title: `Chat ${id}`, selected_document_ids: [], messages, created_at: "" };
  }

  it("gives the question back when the answer failed", async () => {
    mocked.getDocumentsList.mockResolvedValue([doc("contract", "READY")]);
    mocked.sendChatMessage.mockRejectedValue(new Error("The AI service is not available right now."));
    await openDashboard();
    await ask("When is it due?");
    expect(screen.getByRole("alert")).toHaveTextContent("not available");
    expect(screen.getByLabelText("Chat query input")).toHaveValue("When is it due?");
    expect(screen.queryByText("When is it due?")).not.toBeInTheDocument();
  });

  it("does not show a late answer in another chat", async () => {
    mocked.getDocumentsList.mockResolvedValue([doc("contract", "READY")]);
    mocked.getConversationsList.mockResolvedValue([conversation("B")]);
    mocked.getConversationDetail.mockResolvedValue(conversation("B", [reply("B", "Old answer in B")]));
    let answer: (message: api.Message) => void;
    mocked.sendChatMessage.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    await openDashboard();
    await ask("Question in A");
    fireEvent.click(screen.getByText("Chat B"));
    await tick();
    expect(screen.getByLabelText("Chat query input")).toBeEnabled();

    await act(async () => answer(reply("A", "Late answer for A")));
    expect(screen.getByText("Old answer in B")).toBeInTheDocument();
    expect(screen.queryByText("Late answer for A")).not.toBeInTheDocument();
    // The next question must go to chat B, not to A.
    await ask("Question in B");
    expect(mocked.sendChatMessage).toHaveBeenLastCalledWith("Question in B", "B", []);
  });

  it("shows the chat that was clicked last", async () => {
    mocked.getConversationsList.mockResolvedValue([conversation("A"), conversation("B")]);
    let loadA: (loaded: api.Conversation) => void;
    mocked.getConversationDetail.mockImplementation((id) =>
      id === "A" ? new Promise((resolve) => (loadA = resolve)) : Promise.resolve(conversation("B", [reply("B", "Text of B")]))
    );
    await openDashboard();
    fireEvent.click(screen.getByText("Chat A"));
    fireEvent.click(screen.getByText("Chat B"));
    await tick();
    await act(async () => loadA(conversation("A", [reply("A", "Text of A")])));
    expect(screen.getByText("Text of B")).toBeInTheDocument();
    expect(screen.queryByText("Text of A")).not.toBeInTheDocument();
  });
});

describe("loading the dashboard", () => {
  it("keeps the user signed in when the server has a problem", async () => {
    mocked.getDocumentsList.mockRejectedValueOnce(new Error("Request failed (503)"));
    await openDashboard();
    expect(mocked.clearAuthToken).not.toHaveBeenCalled();
    expect(router.push).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Retry"));
    await tick();
    expect(screen.getByLabelText("Chat query input")).toBeInTheDocument();
  });

  it("lets the user sign out when the server has a problem", async () => {
    mocked.getCurrentUser.mockRejectedValue(new Error("Request failed (503)"));
    await openDashboard();
    fireEvent.click(screen.getByText("Sign out"));
    expect(mocked.clearAuthToken).toHaveBeenCalled();
    expect(router.push).toHaveBeenCalledWith("/login");
  });

  it("goes to the login page when the session has expired", async () => {
    // apiFetch removes the token when the server answers 401.
    mocked.getCurrentUser.mockImplementation(async () => {
      mocked.getAuthToken.mockReturnValue(null);
      throw new Error("expired");
    });
    await openDashboard();
    expect(router.push).toHaveBeenCalledWith("/login");
  });
});
