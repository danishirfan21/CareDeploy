import {
  ParticipantKind,
  Room,
  RoomEvent,
  Track,
  type RemoteTrack,
  type RemoteParticipant,
} from "livekit-client";
import {
  MicrophoneDeniedError,
  type TransportEvent,
  type VoiceTransport,
} from "./transport";

/** The part of `Room` this adapter uses; lets tests supply a stand-in that emits real events. */
export type RoomLike = Pick<
  Room,
  | "on"
  | "off"
  | "connect"
  | "disconnect"
  | "startAudio"
  | "canPlaybackAudio"
  | "remoteParticipants"
  | "localParticipant"
>;

type Listener = (...args: never[]) => void;

/** Real LiveKit adapter. Holds only the short-lived participant token, never an API secret. */
export class LiveKitTransport implements VoiceTransport {
  private room: RoomLike;
  private handlers = new Set<(e: TransportEvent) => void>();
  /** One element per subscribed track, so a re-subscription never doubles the audio. */
  private audio = new Map<string, HTMLMediaElement>();
  private bound: Array<[RoomEvent, Listener]> = [];

  constructor(room?: RoomLike) {
    this.room = room ?? new Room({ adaptiveStream: false, dynacast: false });
  }

  private emit(e: TransportEvent) {
    this.handlers.forEach((h) => h(e));
  }

  subscribe(handler: (e: TransportEvent) => void) {
    this.handlers.add(handler);
    return () => {
      this.handlers.delete(handler);
    };
  }

  private listen(event: RoomEvent, fn: Listener) {
    this.room.on(event, fn as never);
    this.bound.push([event, fn]);
  }

  private unlisten() {
    for (const [event, fn] of this.bound) this.room.off(event, fn as never);
    this.bound = [];
  }

  private detachAll() {
    this.audio.forEach((el) => el.remove());
    this.audio.clear();
  }

  async connect(url: string, token: string) {
    const r = this.room;
    this.listen(RoomEvent.Reconnecting, () =>
      this.emit({ type: "reconnecting" }),
    );
    this.listen(RoomEvent.Reconnected, () => this.emit({ type: "connected" }));
    this.listen(RoomEvent.Disconnected, (reason?: unknown) =>
      this.emit({ type: "disconnected", reason: reason?.toString() }),
    );
    this.listen(RoomEvent.ParticipantConnected, (p: RemoteParticipant) => {
      if (p.kind === ParticipantKind.AGENT) this.emit({ type: "agent_joined" });
    });
    this.listen(RoomEvent.ParticipantDisconnected, (p: RemoteParticipant) => {
      if (p.kind === ParticipantKind.AGENT) this.emit({ type: "agent_left" });
    });
    this.listen(RoomEvent.TrackSubscribed, (track: RemoteTrack) => {
      if (track.kind !== Track.Kind.Audio) return;
      const key = track.sid ?? String(this.audio.size);
      if (this.audio.has(key)) return;
      const el = track.attach();
      el.style.display = "none";
      document.body.appendChild(el);
      this.audio.set(key, el);
      this.emit({ type: "agent_audio", subscribed: true });
    });
    this.listen(RoomEvent.TrackUnsubscribed, (track: RemoteTrack) => {
      if (track.kind !== Track.Kind.Audio) return;
      const key = track.sid ?? "";
      track.detach().forEach((el) => el.remove());
      this.audio.get(key)?.remove();
      this.audio.delete(key);
      this.emit({ type: "agent_audio", subscribed: this.audio.size > 0 });
    });
    // The SDK reports whether the browser lets audio play. A block (autoplay policy) arrives as
    // `false`; only a user gesture calling `startAudio()` can clear it.
    this.listen(RoomEvent.AudioPlaybackStatusChanged, (playing: boolean) =>
      this.emit({ type: "audio_playback", allowed: playing }),
    );
    await r.connect(url, token);
    this.emit({ type: "connected" });
    this.emit({ type: "audio_playback", allowed: r.canPlaybackAudio });
    if (
      [...r.remoteParticipants.values()].some(
        (p) => p.kind === ParticipantKind.AGENT,
      )
    ) {
      this.emit({ type: "agent_joined" });
    }
    try {
      await r.localParticipant.setMicrophoneEnabled(true);
    } catch {
      await this.disconnect();
      throw new MicrophoneDeniedError();
    }
  }

  async setMicEnabled(enabled: boolean) {
    await this.room.localParticipant.setMicrophoneEnabled(enabled);
  }

  async startAudio() {
    try {
      await this.room.startAudio();
    } catch {
      return false;
    }
    const allowed = this.room.canPlaybackAudio;
    this.emit({ type: "audio_playback", allowed });
    return allowed;
  }

  async disconnect() {
    this.unlisten();
    await this.room.disconnect();
    this.detachAll();
  }
}
