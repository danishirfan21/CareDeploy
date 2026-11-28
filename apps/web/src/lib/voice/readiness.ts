/**
 * What is actually true about a call, in the order it becomes true. A worker claiming the session
 * proves nothing about audio: the agent must still join the room, its audio must be subscribed,
 * and the browser must allow playback before the caller can be heard.
 */
export type Readiness =
  | "session_created"
  | "worker_claimed"
  | "agent_joined"
  | "media_ready"
  | "conversation_active"
  | "completed"
  | "failed";

export interface ReadinessInput {
  /** Backend session status. */
  status: string | null | undefined;
  /** The agent participant joined the room (reported by the transport, not the backend). */
  agentJoined: boolean;
  /** The agent's audio track is subscribed. */
  agentAudio: boolean;
  /** The browser allows audio playback. */
  playbackAllowed: boolean;
  /** Worker-reported conversation state, e.g. "ready", "listening". */
  conversation: string | null | undefined;
}

const BEFORE_CONVERSATION = new Set(["connecting", "ready"]);

export function deriveReadiness(i: ReadinessInput): Readiness {
  if (i.status === "completed" || i.status === "abandoned") return "completed";
  if (i.status === "failed") return "failed";
  if (i.status !== "active") return "session_created";
  if (!i.agentJoined) return "worker_claimed";
  if (!(i.agentAudio && i.playbackAllowed)) return "agent_joined";
  if (!i.conversation || BEFORE_CONVERSATION.has(i.conversation))
    return "media_ready";
  return "conversation_active";
}

export const READINESS_LABEL: Record<Readiness, string> = {
  session_created: "Waiting for a voice agent worker to pick up the call…",
  worker_claimed: "A worker took the call. Waiting for the agent to join…",
  agent_joined: "The agent joined. Waiting for audio…",
  media_ready: "Audio is ready.",
  conversation_active: "In conversation.",
  completed: "Call completed.",
  failed: "Call failed.",
};
