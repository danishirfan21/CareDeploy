/**
 * Transport boundary for the browser side of a call. The page and hook only see `VoiceTransport`;
 * the real LiveKit adapter and the controlled test adapter implement it. The test adapter is only
 * reachable when NEXT_PUBLIC_VOICE_TEST_TRANSPORT=1 (development and Playwright), so a production
 * build can never swap the real transport out.
 */
export type TransportEvent =
  | { type: "connected" }
  | { type: "reconnecting" }
  | { type: "agent_joined" }
  | { type: "agent_left" }
  /** The agent's audio track is subscribed (true) or went away (false). */
  | { type: "agent_audio"; subscribed: boolean }
  /** Whether the browser currently allows audio playback (autoplay policy). */
  | { type: "audio_playback"; allowed: boolean }
  | { type: "disconnected"; reason?: string };

export class MicrophoneDeniedError extends Error {
  constructor() {
    super("Microphone access was denied");
  }
}

export interface VoiceTransport {
  /** Join the room with a scoped participant token and publish the microphone. */
  connect(url: string, token: string): Promise<void>;
  disconnect(): Promise<void>;
  setMicEnabled(enabled: boolean): Promise<void>;
  /**
   * Ask the browser to allow audio playback. Must be called from a user gesture. Resolves to
   * whether playback is allowed afterwards, so the caller can report success or failure.
   */
  startAudio(): Promise<boolean>;
  subscribe(handler: (e: TransportEvent) => void): () => void;
}

export async function createTransport(): Promise<VoiceTransport> {
  if (process.env.NEXT_PUBLIC_VOICE_TEST_TRANSPORT === "1") {
    const { createTestTransport } = await import("./test-transport");
    return createTestTransport();
  }
  const { LiveKitTransport } = await import("./livekit-transport");
  return new LiveKitTransport();
}
