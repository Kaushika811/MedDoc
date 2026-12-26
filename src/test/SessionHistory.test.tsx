import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import Dashboard from "@/pages/Dashboard";
import ReviewApproval from "@/pages/ReviewApproval";
import * as api from "@/lib/api";

function ReviewLocationSpy() {
  const loc = useLocation();
  return <div data-testid="review-location-spy">{JSON.stringify({ pathname: loc.pathname, state: loc.state })}</div>;
}

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    getDashboardStats: vi.fn(),
    listSessions: vi.fn(),
    getSession: vi.fn(),
    getReviewForm: vi.fn(),
    saveReviewForm: vi.fn(),
    approveSession: vi.fn(),
    downloadSessionPdf: vi.fn(),
  };
});

const baseForm: api.ReviewFormData = {
  patientName: "Ananya",
  age: "18",
  gender: "Female",
  chiefComplaint: "Fever",
  timeOfOnset: "2 days",
  presentIllness: "High fever",
  consciousnessLevel: "Alert",
  orientationPerson: true,
  orientationPlace: true,
  orientationTime: true,
  knownConditions: "",
  drugAllergies: "None",
  currentMedications: "",
  bloodPressure: "120/80",
  heartRate: "88",
  temperature: "100.4",
  respiratoryRate: "16",
  oxygenSaturation: "98",
  provisionalDiagnosis: "",
  investigationsOrdered: "",
  medicationsInterventions: "",
  disposition: "",
  consentObtained: "yes",
  consentNotObtainedReason: "",
  attendantName: "",
};

describe("Phase 3: Dashboard Session History & ReviewApproval View/Edit", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getDashboardStats).mockResolvedValue({
      active_sessions: 1,
      pending_review: 1,
      approved_today: 1,
      avg_time_saved_percent: 68,
    });
    vi.mocked(api.listSessions).mockResolvedValue([
      {
        id: "ER-ACTIVE-1",
        context: "emergency",
        mode: "passive-listening",
        listening_status: "on",
        started_at: "2020-01-01T10:00:00Z",
        last_updated_at: "2026-12-26T05:00:00Z",
        patient_name: "Rohan",
        approved: false,
      },
      {
        id: "ER-PENDING-1",
        context: "non-emergency",
        mode: "review_pending",
        listening_status: "reviewing",
        started_at: "2021-05-10T08:00:00Z",
        last_updated_at: "2026-12-26T04:05:00Z",
        patient_name: "Ananya",
        approved: false,
      },
      {
        id: "ER-APPROVED-1",
        context: "emergency",
        mode: "completed",
        listening_status: "locked",
        started_at: "2022-07-15T12:00:00Z",
        last_updated_at: "2026-12-26T03:10:00Z",
        patient_name: null,
        approved: true,
      },
    ]);
    vi.mocked(api.getReviewForm).mockResolvedValue(baseForm);
    vi.mocked(api.saveReviewForm).mockResolvedValue({ ok: true });
    vi.mocked(api.downloadSessionPdf).mockResolvedValue(undefined);
  });

  it("displays Active, Pending Review, Approved statuses, uses started_at, and locks approved edits", async () => {
    render(
      <MemoryRouter initialEntries={["/dashboard"]}>
        <Routes>
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/review" element={<ReviewLocationSpy />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText("ER-ACTIVE-1")).toBeInTheDocument();
      expect(screen.getByText("ER-PENDING-1")).toBeInTheDocument();
      expect(screen.getByText("ER-APPROVED-1")).toBeInTheDocument();
    });

    const table = screen.getByRole("table");
    expect(within(table).getByText("Active")).toBeInTheDocument();
    expect(within(table).getByText("Pending Review")).toBeInTheDocument();
    expect(within(table).getByText("Approved")).toBeInTheDocument();
    expect(screen.getByText("Rohan")).toBeInTheDocument();
    expect(screen.getByText("Ananya")).toBeInTheDocument();
    expect(screen.getByText("Not available")).toBeInTheDocument();

    // Verify consultation date comes from started_at (not last_updated_at)
    const expectedStartedDate = new Date("2020-01-01T10:00:00Z").toLocaleString();
    expect(screen.getByText(expectedStartedDate)).toBeInTheDocument();

    // Old bottom selected-session panel must NOT be rendered
    expect(screen.queryByText(/Selected Session:/i)).not.toBeInTheDocument();

    // Actions are hidden by default on all rows
    const activeActions = screen.getByTestId("row-actions-ER-ACTIVE-1");
    const pendingActions = screen.getByTestId("row-actions-ER-PENDING-1");
    const approvedActions = screen.getByTestId("row-actions-ER-APPROVED-1");
    expect(activeActions.className).toContain("opacity-0");
    expect(pendingActions.className).toContain("opacity-0");
    expect(approvedActions.className).toContain("opacity-0");

    // Hovering pending row reveals ONLY that row's actions
    const pendingRow = screen.getByText("ER-PENDING-1").closest("tr")!;
    fireEvent.mouseEnter(pendingRow);
    expect(pendingActions.className).toContain("opacity-100");
    expect(activeActions.className).toContain("opacity-0");
    expect(approvedActions.className).toContain("opacity-0");

    // Leaving pending row hides its actions again
    fireEvent.mouseLeave(pendingRow);
    expect(pendingActions.className).toContain("opacity-0");

    // Each row has its own View and Edit buttons; approved row's Edit is disabled
    expect(screen.getByRole("button", { name: /View Form for ER-PENDING-1/i })).toBeEnabled();
    expect(screen.getByRole("button", { name: /Edit Form for ER-PENDING-1/i })).toBeEnabled();
    expect(screen.getByRole("button", { name: /View Form for ER-APPROVED-1/i })).toBeEnabled();
    expect(screen.getByRole("button", { name: /Edit Form for ER-APPROVED-1/i })).toBeDisabled();

    // Clicking View navigates to /review with viewMode: "view" and approved: true
    fireEvent.click(screen.getByRole("button", { name: /View Form for ER-APPROVED-1/i }));
    await waitFor(() => {
      expect(screen.getByTestId("review-location-spy")).toHaveTextContent(
        JSON.stringify({
          pathname: "/review",
          state: { sessionId: "ER-APPROVED-1", viewMode: "view", fromHistory: true, approved: true },
        })
      );
    });
  });

  it("navigates to Edit Form with viewMode edit when clicking Edit icon on pending row", async () => {
    render(
      <MemoryRouter initialEntries={["/dashboard"]}>
        <Routes>
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/review" element={<ReviewLocationSpy />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText("ER-PENDING-1")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Edit Form for ER-PENDING-1/i }));
    await waitFor(() => {
      expect(screen.getByTestId("review-location-spy")).toHaveTextContent(
        JSON.stringify({
          pathname: "/review",
          state: { sessionId: "ER-PENDING-1", viewMode: "edit", fromHistory: true, approved: false },
        })
      );
    });
  });

  it("View Form displays saved info in read-only mode and downloads PDF via GET /pdf", async () => {
    vi.mocked(api.getSession).mockResolvedValue({
      id: "ER-PENDING-1",
      context: "non-emergency",
      mode: "review_pending",
      listening_status: "reviewing",
      started_at: "2026-12-26T04:00:00Z",
      last_updated_at: "2026-12-26T04:05:00Z",
      transcript: [],
    });

    render(
      <MemoryRouter
        initialEntries={[
          { pathname: "/review", state: { sessionId: "ER-PENDING-1", viewMode: "view", fromHistory: true, approved: false } },
        ]}
      >
        <Routes>
          <Route path="/review" element={<ReviewApproval />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/Patient Name/i)).toHaveValue("Ananya");
    });

    expect(screen.getByLabelText(/Patient Name/i)).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Save Changes/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Download Summary \(PDF\)/i }));
    await waitFor(() => {
      expect(api.downloadSessionPdf).toHaveBeenCalledWith("ER-PENDING-1");
    });
    expect(api.approveSession).not.toHaveBeenCalled();
  });

  it("Edit Form hides PDF and Approve, saves changes, and navigates to View Form with updated info", async () => {
    vi.mocked(api.getSession).mockResolvedValue({
      id: "ER-PENDING-1",
      context: "non-emergency",
      mode: "review_pending",
      listening_status: "reviewing",
      started_at: "2026-12-26T04:00:00Z",
      last_updated_at: "2026-12-26T04:05:00Z",
      transcript: [],
    });
    vi.mocked(api.getReviewForm)
      .mockResolvedValueOnce(baseForm)
      .mockResolvedValueOnce({ ...baseForm, patientName: "Ananya R." });

    render(
      <MemoryRouter
        initialEntries={[
          { pathname: "/review", state: { sessionId: "ER-PENDING-1", viewMode: "edit", fromHistory: true, approved: false } },
        ]}
      >
        <Routes>
          <Route path="/review" element={<ReviewApproval />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/Patient Name/i)).toHaveValue("Ananya");
    });

    // Edit Form must NOT show Download Summary (PDF) or Approve & Finalize
    expect(screen.queryByRole("button", { name: /Download Summary \(PDF\)/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve & Finalize/i })).not.toBeInTheDocument();

    const nameInput = screen.getByLabelText(/Patient Name/i);
    expect(nameInput).not.toBeDisabled();
    fireEvent.change(nameInput, { target: { value: "Ananya R." } });

    fireEvent.click(screen.getByRole("button", { name: /Save Changes/i }));

    await waitFor(() => {
      expect(api.saveReviewForm).toHaveBeenCalledWith(
        "ER-PENDING-1",
        expect.objectContaining({ patientName: "Ananya R." })
      );
      // Automatically navigated to View Form (read-only) with latest saved data & PDF button
      expect(screen.getByLabelText(/Patient Name/i)).toBeDisabled();
      expect(screen.getByLabelText(/Patient Name/i)).toHaveValue("Ananya R.");
      expect(screen.getByRole("button", { name: /Download Summary \(PDF\)/i })).toBeInTheDocument();
    });

    expect(api.approveSession).not.toHaveBeenCalled();
  });

  it("remains in Edit Form and displays an error when Save Changes fails", async () => {
    vi.mocked(api.getSession).mockResolvedValue({
      id: "ER-PENDING-1",
      context: "non-emergency",
      mode: "review_pending",
      listening_status: "reviewing",
      started_at: "2026-12-26T04:00:00Z",
      last_updated_at: "2026-12-26T04:05:00Z",
      transcript: [],
    });
    vi.mocked(api.saveReviewForm).mockRejectedValueOnce(new Error("Database write failed"));

    render(
      <MemoryRouter
        initialEntries={[
          { pathname: "/review", state: { sessionId: "ER-PENDING-1", viewMode: "edit", fromHistory: true, approved: false } },
        ]}
      >
        <Routes>
          <Route path="/review" element={<ReviewApproval />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/Patient Name/i)).toHaveValue("Ananya");
    });

    fireEvent.click(screen.getByRole("button", { name: /Save Changes/i }));

    await waitFor(() => {
      expect(screen.getByText(/Database write failed/i)).toBeInTheDocument();
    });
    // Still in Edit Form: input remains enabled and Save Changes remains visible
    expect(screen.getByLabelText(/Patient Name/i)).not.toBeDisabled();
    expect(screen.getByRole("button", { name: /Save Changes/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Download Summary \(PDF\)/i })).not.toBeInTheDocument();
  });

  it("enforces read-only when session is already approved", async () => {
    vi.mocked(api.getSession).mockResolvedValue({
      id: "ER-APPROVED-1",
      context: "emergency",
      mode: "completed",
      listening_status: "locked",
      started_at: "2026-12-26T03:00:00Z",
      last_updated_at: "2026-12-26T03:10:00Z",
      transcript: [],
    });

    render(
      <MemoryRouter
        initialEntries={[
          { pathname: "/review", state: { sessionId: "ER-APPROVED-1", viewMode: "edit", fromHistory: true, approved: true } },
        ]}
      >
        <Routes>
          <Route path="/review" element={<ReviewApproval />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/Patient Name/i)).toHaveValue("Ananya");
    });
    expect(screen.getByLabelText(/Patient Name/i)).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Save Changes/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve & Finalize/i })).not.toBeInTheDocument();
    expect(screen.getByText(/finalized and approved/i)).toBeInTheDocument();
  });

  it("enforces read-only for an approved session even if navigation state says approved: false", async () => {
    vi.mocked(api.getSession).mockResolvedValue({
      id: "ER-APPROVED-1",
      context: "emergency",
      mode: "completed",
      listening_status: "locked",
      started_at: "2026-12-26T03:00:00Z",
      last_updated_at: "2026-12-26T03:10:00Z",
      transcript: [],
    });

    render(
      <MemoryRouter
        initialEntries={[
          { pathname: "/review", state: { sessionId: "ER-APPROVED-1", viewMode: "edit", fromHistory: true, approved: false } },
        ]}
      >
        <Routes>
          <Route path="/review" element={<ReviewApproval />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/Patient Name/i)).toHaveValue("Ananya");
    });
    expect(screen.getByLabelText(/Patient Name/i)).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Save Changes/i })).not.toBeInTheDocument();
  });

  it("resets approval state when navigating from an approved session to a pending session in Edit Form", async () => {
    const { useNavigate } = await import("react-router-dom");

    function SessionSwitcher() {
      const navigate = useNavigate();
      return (
        <div>
          <button
            type="button"
            onClick={() =>
              navigate("/review", {
                state: { sessionId: "ER-PENDING-1", viewMode: "edit", fromHistory: true, approved: false },
              })
            }
          >
            Switch To Pending
          </button>
          <ReviewApproval />
        </div>
      );
    }

    vi.mocked(api.getSession)
      .mockResolvedValueOnce({
        id: "ER-APPROVED-1",
        context: "emergency",
        mode: "completed",
        listening_status: "locked",
        started_at: "2026-12-26T03:00:00Z",
        last_updated_at: "2026-12-26T03:10:00Z",
        transcript: [],
      })
      .mockResolvedValueOnce({
        id: "ER-PENDING-1",
        context: "non-emergency",
        mode: "review_pending",
        listening_status: "reviewing",
        started_at: "2026-12-26T04:00:00Z",
        last_updated_at: "2026-12-26T04:05:00Z",
        transcript: [],
      });

    vi.mocked(api.getReviewForm)
      .mockResolvedValueOnce({ ...baseForm, patientName: "Approved Patient" })
      .mockResolvedValueOnce({ ...baseForm, patientName: "Pending Patient" });

    render(
      <MemoryRouter
        initialEntries={[
          { pathname: "/review", state: { sessionId: "ER-APPROVED-1", viewMode: "view", fromHistory: true, approved: true } },
        ]}
      >
        <Routes>
          <Route path="/review" element={<SessionSwitcher />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/Patient Name/i)).toHaveValue("Approved Patient");
    });
    expect(screen.getByLabelText(/Patient Name/i)).toBeDisabled();

    // Navigate to pending session in Edit Form using the same mounted ReviewApproval
    fireEvent.click(screen.getByRole("button", { name: /Switch To Pending/i }));

    await waitFor(() => {
      expect(screen.getByLabelText(/Patient Name/i)).toHaveValue("Pending Patient");
    });
    expect(screen.getByLabelText(/Patient Name/i)).not.toBeDisabled();
    expect(screen.getByRole("button", { name: /Save Changes/i })).toBeInTheDocument();
  });

  it("blocks editing, saving, approval, and PDF download when getSession fails", async () => {
    vi.mocked(api.getSession).mockRejectedValueOnce(new Error("Backend unreachable"));

    render(
      <MemoryRouter
        initialEntries={[
          { pathname: "/review", state: { sessionId: "ER-PENDING-1", viewMode: "edit", fromHistory: true, approved: false } },
        ]}
      >
        <Routes>
          <Route path="/review" element={<ReviewApproval />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText(/Unable to verify session approval status/i)).toBeInTheDocument();
    });

    expect(screen.getByLabelText(/Patient Name/i)).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Save Changes/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve & Finalize/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Download Summary \(PDF\)/i })).not.toBeInTheDocument();
  });

  it("Save as Pending in live Review saves form without approving and navigates to Dashboard", async () => {
    vi.mocked(api.getSession).mockResolvedValue({
      id: "ER-PENDING-1",
      context: "emergency",
      mode: "review-pending",
      listening_status: "reviewing",
      started_at: "2026-12-26T04:00:00Z",
      last_updated_at: "2026-12-26T04:05:00Z",
      transcript: [],
    });

    render(
      <MemoryRouter
        initialEntries={[
          { pathname: "/review", state: { sessionId: "ER-PENDING-1" } },
        ]}
      >
        <Routes>
          <Route path="/review" element={<ReviewApproval />} />
          <Route path="/dashboard" element={<div>Dashboard Page</div>} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/Patient Name/i)).toHaveValue("Ananya");
    });

    const savePendingBtn = screen.getByRole("button", { name: /Save as Pending/i });
    const approveBtn = screen.getByRole("button", { name: /Approve & Finalize Emergency Intake/i });
    expect(savePendingBtn).toBeEnabled();
    expect(approveBtn).toBeEnabled();

    fireEvent.click(savePendingBtn);

    await waitFor(() => {
      expect(api.saveReviewForm).toHaveBeenCalledWith(
        "ER-PENDING-1",
        expect.objectContaining({ patientName: "Ananya" })
      );
      expect(screen.getByText("Dashboard Page")).toBeInTheDocument();
    });
    expect(api.approveSession).not.toHaveBeenCalled();
  });

  it("stays on Review page and shows error when Save as Pending fails", async () => {
    vi.mocked(api.getSession).mockResolvedValue({
      id: "ER-PENDING-1",
      context: "emergency",
      mode: "review-pending",
      listening_status: "reviewing",
      started_at: "2026-12-26T04:00:00Z",
      last_updated_at: "2026-12-26T04:05:00Z",
      transcript: [],
    });
    vi.mocked(api.saveReviewForm).mockRejectedValueOnce(new Error("Save pending failed"));

    render(
      <MemoryRouter
        initialEntries={[
          { pathname: "/review", state: { sessionId: "ER-PENDING-1" } },
        ]}
      >
        <Routes>
          <Route path="/review" element={<ReviewApproval />} />
          <Route path="/dashboard" element={<div>Dashboard Page</div>} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/Patient Name/i)).toHaveValue("Ananya");
    });

    fireEvent.click(screen.getByRole("button", { name: /Save as Pending/i }));

    await waitFor(() => {
      expect(screen.getByText(/Save pending failed/i)).toBeInTheDocument();
    });
    expect(screen.queryByText("Dashboard Page")).not.toBeInTheDocument();
    expect(api.approveSession).not.toHaveBeenCalled();
  });
});
