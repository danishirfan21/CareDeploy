import { EventEmitter } from "node:events";
import { expect, test } from "@playwright/test";
import { RoomEvent, Track } from "livekit-client";
import {
  LiveKitTransport,
  type RoomLike,
} from "../src/lib/voice/livekit-transport";
import type { TransportEvent } from "../src/lib/voice/transport";

// Contract tests of the real LiveKit adapter against a stand-in Room that emits the SDK's own
// RoomEvent names (imported from livekit-client, not retyped). They prove the adapter reacts to the
// SDK's audio-playback event and cleans up after itself. They do not play audio and do not prove
// real browser autoplay behaviour.

class FakeEl {
  style: Record<string, string> = {};
  removed = false;
  remove() {
    this.removed = true;
  }
}

class FakeRoom extends EventEmitter {
  canPlaybackAudio = false;
  startCalls = 0;
  startFails = false;
  remoteParticipants = new Map();
  localParticipant = { setMicrophoneEnabled: async () => undefined };
  async connect() {}
  async disconnect() {}
  async startAudio() {
    this.startCalls += 1;
    if (this.startFails) throw new Error("blocked");
    this.canPlaybackAudio = true;
    this.emit(RoomEvent.AudioPlaybackStatusChanged, true);
  }
}

function track(sid: string) {
  const els: FakeEl[] = [];
  return {
    sid,
    kind: Track.Kind.Audio,
    attach() {
      const el = new FakeEl();
      els.push(el);
      return el;
    },
    detach() {
      return els;
    },
    els,
  };
}

function setup() {
  const appended: FakeEl[] = [];
  (globalThis as unknown as { document: unknown }).document = {
    body: { appendChild: (el: FakeEl) => appended.push(el) },
  };
  const room = new FakeRoom();
  const transport = new LiveKitTransport(room as unknown as RoomLike);
  const events: TransportEvent[] = [];
  transport.subscribe((e) => events.push(e));
  return { room, transport, events, appended };
}

test("the SDK's audio-playback event drives the blocked state", async () => {
  const { room, transport, events } = setup();
  await transport.connect("wss://x", "t");
  expect(events).toContainEqual({ type: "audio_playback", allowed: false });
  room.emit(RoomEvent.AudioPlaybackStatusChanged, true);
  room.emit(RoomEvent.AudioPlaybackStatusChanged, false);
  const playback = events.filter((e) => e.type === "audio_playback");
  expect(playback.map((e) => (e as { allowed: boolean }).allowed)).toEqual([
    false,
    true,
    false,
  ]);
});

test("startAudio calls room.startAudio and reports success or failure", async () => {
  const { room, transport, events } = setup();
  await transport.connect("wss://x", "t");
  room.startFails = true;
  expect(await transport.startAudio()).toBe(false);
  room.startFails = false;
  expect(await transport.startAudio()).toBe(true);
  expect(room.startCalls).toBe(2);
  expect(events.at(-1)).toEqual({ type: "audio_playback", allowed: true });
});

test("a re-subscribed track never doubles the audio element", async () => {
  const { room, transport, appended } = setup();
  await transport.connect("wss://x", "t");
  const t = track("TR_1");
  room.emit(RoomEvent.TrackSubscribed, t, {}, {});
  room.emit(RoomEvent.TrackSubscribed, t, {}, {});
  expect(appended).toHaveLength(1);
  room.emit(RoomEvent.TrackUnsubscribed, t, {}, {});
  expect(appended[0].removed).toBe(true);
  room.emit(RoomEvent.TrackSubscribed, t, {}, {});
  expect(appended).toHaveLength(2);
});

test("disconnect removes every listener and audio element", async () => {
  const { room, transport, appended } = setup();
  await transport.connect("wss://x", "t");
  room.emit(RoomEvent.TrackSubscribed, track("TR_9"), {}, {});
  expect(room.listenerCount(RoomEvent.AudioPlaybackStatusChanged)).toBe(1);
  await transport.disconnect();
  for (const name of [
    RoomEvent.AudioPlaybackStatusChanged,
    RoomEvent.TrackSubscribed,
    RoomEvent.TrackUnsubscribed,
    RoomEvent.Disconnected,
    RoomEvent.ParticipantConnected,
  ]) {
    expect(room.listenerCount(name)).toBe(0);
  }
  expect(appended.every((el) => el.removed)).toBe(true);
});
