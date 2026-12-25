import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import IntakeSession from "@/pages/IntakeSession";
import * as api from "@/lib/api";

const mockNavigate = vi.fn();

vi.mock("react-router-dom", async () => {
  const actual = await vi.importActual<typeof import("react-router-dom")>("react-router-dom");
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  };
});

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    createSession: vi.fn(),
    uploadAudio: vi.fn(),
    generateQuestions: vi.fn(),
    runExtraction: vi.fn(),
    getSession: vi.fn(),
  };
});

let recorderInstanceCount = 0;

class FakeMediaRecorder {
  static isTypeSupported = vi.fn(() => true);
  state: "inactive" | "recording" | "paused" = "inactive";
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  onerror: (() => void) | null = null;
  private instanceTag: string;
  private chunksToEmitOnStop: Blob[];

  constructor(_stream: MediaStream, _options?: { mimeType?: string }) {
    recorderInstanceCount += 1;
    this.instanceTag = `rec${recorderInstanceCount}`;
    this.chunksToEmitOnStop = [new Blob([`final-${this.instanceTag}`], { type: "audio/webm" })];
  }

  start(_timeslice?: number) {
    this.state = "recording";
    // Simulate an initial chunk already buffered during recording
    if (this.ondataavailable) {
      this.ondataavailable({ data: new Blob([`init-${this.instanceTag}`], { type: "audio/webm" }) });
    }
  }

  stop() {
    this.state = "inactive";
    // W3C spec: final dataavailable fires before stop
    setTimeout(() => {
      if (this.ondataavailable) {
        for (const chunk of this.chunksToEmitOnStop) {
          this.ondataavailable({ data: chunk });
        }
      }
      if (this.onstop) {
        this.onstop();
      }
    }, 10);
  }
}

describe("IntakeSession Proceed to Live Case Summary workflow", () => {
  const mockTrackStop = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    recorderInstanceCount = 0;
    vi.mocked(api.createSession).mockResolvedValue({
      id: "ER-TEST-001",
      session: {
        id: "ER-TEST-001",
        context: "emergency",
        mode: "passive-listening",
        listening_status: "on",
        started_at: "2026-01-01T00:00:00Z",
        last_updated_at: "2026-01-01T00:00:00Z",
        transcript: [],
      },
    });
    vi.mocked(api.uploadAudio).mockResolvedValue({
      appended: 1,
      transcript: [{ id: 1, text: "Patient has fever.", speaker: "Patient", timestamp: "00:02" }],
    });
    vi.mocked(api.runExtraction).mockResolvedValue({
      summary: {} as api.LiveSummaryState,
    });

    Object.defineProperty(globalThis, "MediaRecorder", {
      writable: true,
      configurable: true,
      value: FakeMediaRecorder,
    });

    Object.defineProperty(navigator, "mediaDevices", {
      writable: true,
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({
          getTracks: () => [{ stop: mockTrackStop }],
        }),
      },
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("stops active MediaRecorder, collects final chunk, uploads, and navigates to /form", async () => {
    render(
      <MemoryRouter>
        <IntakeSession />
      </MemoryRouter>
    );

    fireEvent.click(screen.getByRole("button", { name: /Start Ambient Listening/i }));

    await waitFor(() => {
      expect(screen.getAllByRole("button", { name: /Pause Listening/i }).length).toBeGreaterThan(0);
    });

    fireEvent.click(screen.getByRole("button", { name: /Proceed to Live Case Summary/i }));

    await waitFor(() => {
      expect(api.uploadAudio).toHaveBeenCalledTimes(1);
    });

    const [sid, uploadedBlob, filename] = vi.mocked(api.uploadAudio).mock.calls[0];
    expect(sid).toBe("ER-TEST-001");
    expect(filename).toBe("chunk.webm");
    // Contains both init-rec1 (9 bytes) and final-rec1 (10 bytes)
    expect(uploadedBlob.size).toBe(19);
    expect(mockTrackStop).toHaveBeenCalled();

    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith("/form", { state: { sessionId: "ER-TEST-001" } });
    });
  });

  it("uploads accumulated chunks when recording was paused after a failed pause upload", async () => {
    vi.mocked(api.uploadAudio)
      .mockRejectedValueOnce(new Error("Temporary network error"))
      .mockResolvedValueOnce({
        appended: 1,
        transcript: [{ id: 1, text: "Recovered upload.", speaker: "Unknown", timestamp: "00:01" }],
      });

    render(
      <MemoryRouter>
        <IntakeSession />
      </MemoryRouter>
    );

    fireEvent.click(screen.getByRole("button", { name: /Start Ambient Listening/i }));
    await waitFor(() => {
      expect(screen.getAllByRole("button", { name: /Pause Listening/i }).length).toBeGreaterThan(0);
    });

    // Pause fails to upload, keeping chunks buffered
    fireEvent.click(screen.getAllByRole("button", { name: /Pause Listening/i })[0]);
    await waitFor(() => {
      expect(screen.getAllByText(/Temporary network error/i).length).toBeGreaterThan(0);
    });
    expect(mockNavigate).not.toHaveBeenCalled();

    // Proceed uploads the buffered chunks and navigates
    fireEvent.click(screen.getByRole("button", { name: /Proceed to Live Case Summary/i }));
    await waitFor(() => {
      expect(api.uploadAudio).toHaveBeenCalledTimes(2);
      expect(mockNavigate).toHaveBeenCalledWith("/form", { state: { sessionId: "ER-TEST-001" } });
    });
  });

  it("navigates without empty upload when no audio chunks remain", async () => {
    render(
      <MemoryRouter>
        <IntakeSession />
      </MemoryRouter>
    );

    fireEvent.click(screen.getByRole("button", { name: /Start Ambient Listening/i }));
    await waitFor(() => {
      expect(screen.getAllByRole("button", { name: /Pause Listening/i }).length).toBeGreaterThan(0);
    });

    // Pause succeeds and uploads/clears all chunks
    fireEvent.click(screen.getAllByRole("button", { name: /Pause Listening/i })[0]);
    await waitFor(() => {
      expect(api.uploadAudio).toHaveBeenCalledTimes(1);
    });

    // Proceed should NOT trigger another upload
    fireEvent.click(screen.getByRole("button", { name: /Proceed to Live Case Summary/i }));
    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith("/form", { state: { sessionId: "ER-TEST-001" } });
    });
    expect(api.uploadAudio).toHaveBeenCalledTimes(1);
  });

  it("displays an error and prevents navigation when upload fails on Proceed", async () => {
    vi.mocked(api.uploadAudio).mockRejectedValue(new Error("Sarvam transcription failed"));

    render(
      <MemoryRouter>
        <IntakeSession />
      </MemoryRouter>
    );

    fireEvent.click(screen.getByRole("button", { name: /Start Ambient Listening/i }));
    await waitFor(() => {
      expect(screen.getAllByRole("button", { name: /Pause Listening/i }).length).toBeGreaterThan(0);
    });

    fireEvent.click(screen.getByRole("button", { name: /Proceed to Live Case Summary/i }));

    await waitFor(() => {
      expect(screen.getAllByText(/Sarvam transcription failed/i).length).toBeGreaterThan(0);
    });
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it("prevents duplicate uploads on repeated Proceed clicks", async () => {
    let resolveUpload!: (val: { appended: number; transcript: api.TranscriptLine[] }) => void;
    vi.mocked(api.uploadAudio).mockImplementation(
      () =>
        new Promise((res) => {
          resolveUpload = res;
        })
    );

    render(
      <MemoryRouter>
        <IntakeSession />
      </MemoryRouter>
    );

    fireEvent.click(screen.getByRole("button", { name: /Start Ambient Listening/i }));
    await waitFor(() => {
      expect(screen.getAllByRole("button", { name: /Pause Listening/i }).length).toBeGreaterThan(0);
    });

    const proceedBtn = screen.getByRole("button", { name: /Proceed to Live Case Summary/i });
    fireEvent.click(proceedBtn);
    fireEvent.click(proceedBtn);
    fireEvent.click(proceedBtn);

    await waitFor(() => {
      expect(api.uploadAudio).toHaveBeenCalledTimes(1);
    });

    resolveUpload({
      appended: 1,
      transcript: [{ id: 1, text: "Done.", speaker: "Unknown", timestamp: "00:01" }],
    });

    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledTimes(1);
    });
  });

  it("uploads two separate segments in order after Failed Pause -> Resume -> Proceed", async () => {
    vi.mocked(api.uploadAudio)
      .mockRejectedValueOnce(new Error("Network error on pause"))
      .mockResolvedValueOnce({
        appended: 1,
        transcript: [{ id: 1, text: "Segment 1.", speaker: "Unknown", timestamp: "00:01" }],
      })
      .mockResolvedValueOnce({
        appended: 1,
        transcript: [
          { id: 1, text: "Segment 1.", speaker: "Unknown", timestamp: "00:01" },
          { id: 2, text: "Segment 2.", speaker: "Unknown", timestamp: "00:05" },
        ],
      });

    render(
      <MemoryRouter>
        <IntakeSession />
      </MemoryRouter>
    );

    // First recording
    fireEvent.click(screen.getByRole("button", { name: /Start Ambient Listening/i }));
    await waitFor(() => {
      expect(screen.getAllByRole("button", { name: /Pause Listening/i }).length).toBeGreaterThan(0);
    });

    // Pause fails to upload -> segment 1 stays queued
    fireEvent.click(screen.getAllByRole("button", { name: /Pause Listening/i })[0]);
    await waitFor(() => {
      expect(screen.getAllByText(/Network error on pause/i).length).toBeGreaterThan(0);
    });

    // Resume creates a second MediaRecorder -> segment 2
    fireEvent.click(screen.getAllByRole("button", { name: /Resume Listening/i })[0]);
    await waitFor(() => {
      expect(screen.getAllByRole("button", { name: /Pause Listening/i }).length).toBeGreaterThan(0);
    });

    // Proceed uploads segment 1, then segment 2 as two separate calls (never concatenated)
    fireEvent.click(screen.getByRole("button", { name: /Proceed to Live Case Summary/i }));

    await waitFor(() => {
      expect(api.uploadAudio).toHaveBeenCalledTimes(3); // 1 failed pause + 2 proceed uploads
      expect(mockNavigate).toHaveBeenCalledWith("/form", { state: { sessionId: "ER-TEST-001" } });
    });

    const firstSegmentSize = vi.mocked(api.uploadAudio).mock.calls[1][1].size;
    const secondSegmentSize = vi.mocked(api.uploadAudio).mock.calls[2][1].size;
    expect(firstSegmentSize).toBe(19); // init-rec1 + final-rec1
    expect(secondSegmentSize).toBe(19); // init-rec2 + final-rec2
  });

  it("retains queue on failed first Proceed upload and retries both segments in order", async () => {
    vi.mocked(api.uploadAudio)
      .mockRejectedValueOnce(new Error("Pause failed"))
      .mockRejectedValueOnce(new Error("Retry 1 failed"))
      .mockResolvedValueOnce({
        appended: 1,
        transcript: [{ id: 1, text: "Segment 1.", speaker: "Unknown", timestamp: "00:01" }],
      })
      .mockResolvedValueOnce({
        appended: 1,
        transcript: [
          { id: 1, text: "Segment 1.", speaker: "Unknown", timestamp: "00:01" },
          { id: 2, text: "Segment 2.", speaker: "Unknown", timestamp: "00:05" },
        ],
      });

    render(
      <MemoryRouter>
        <IntakeSession />
      </MemoryRouter>
    );

    // Record 1 & fail pause
    fireEvent.click(screen.getByRole("button", { name: /Start Ambient Listening/i }));
    await waitFor(() => {
      expect(screen.getAllByRole("button", { name: /Pause Listening/i }).length).toBeGreaterThan(0);
    });
    fireEvent.click(screen.getAllByRole("button", { name: /Pause Listening/i })[0]);
    await waitFor(() => {
      expect(screen.getAllByText(/Pause failed/i).length).toBeGreaterThan(0);
    });

    // Resume & record 2
    fireEvent.click(screen.getAllByRole("button", { name: /Resume Listening/i })[0]);
    await waitFor(() => {
      expect(screen.getAllByRole("button", { name: /Pause Listening/i }).length).toBeGreaterThan(0);
    });

    // First Proceed fails on segment 1, stops immediately, retains both segments
    fireEvent.click(screen.getByRole("button", { name: /Proceed to Live Case Summary/i }));
    await waitFor(() => {
      expect(screen.getAllByText(/Retry 1 failed/i).length).toBeGreaterThan(0);
    });
    expect(mockNavigate).not.toHaveBeenCalled();
    expect(api.uploadAudio).toHaveBeenCalledTimes(2);

    // Second Proceed retries segment 1 then uploads segment 2 in order
    fireEvent.click(screen.getByRole("button", { name: /Proceed to Live Case Summary/i }));
    await waitFor(() => {
      expect(api.uploadAudio).toHaveBeenCalledTimes(4);
      expect(mockNavigate).toHaveBeenCalledWith("/form", { state: { sessionId: "ER-TEST-001" } });
    });
  });
});
