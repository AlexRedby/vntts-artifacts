import hashlib
import io
import json
import struct
import unittest
import wave
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from vntts_artifacts.audio import (
    PCM16_MONO_WAV_FORMAT,
    Pcm16MonoWavError,
    probe_pcm16_mono_wav,
    read_pcm16_mono_wav,
    write_pcm16_wav,
)
from vntts_artifacts.file_integrity import sha256_file
from vntts_artifacts.game_pack import (
    GAME_PACK_SCHEMA,
    GAME_PACK_SCHEMA_VERSION,
    GamePackError,
    create_game_pack_artifact_bindings,
    load_game_pack,
    validate_game_pack_artifact_bindings,
    write_game_pack,
)
from vntts_artifacts.generated_audio import (
    GeneratedAudioIndex,
    GeneratedAudioManifestError,
    load_generated_audio_manifest,
    text_sha256,
    write_generated_audio_manifest,
)
from vntts_artifacts.hashing import text_sha256 as shared_text_sha256
from vntts_artifacts.live_sequence import (
    LiveSequencePlanError,
    load_live_sequence_plan,
    write_live_sequence_plan,
)
from vntts_artifacts.story_index import StoryIndexError, load_story_index, write_story_index
from vntts_artifacts.text_utils import slugify
from vntts_artifacts.voice_generation_queue import (
    VoiceGenerationQueueError,
    load_voice_generation_queue,
    write_voice_generation_queue,
)
from vntts_artifacts.voice_manifest import (
    VoiceManifestError,
    load_voice_manifest,
    upsert_voice_manifest_entry,
    validate_voice_manifest,
    write_voice_manifest,
)


@dataclass(frozen=True)
class ProducerLine:
    record_type: str
    line_id: str
    chapter: str
    sequence: int
    speaker: str
    text: str
    kind: str
    producer_field: str


class ContractTest(unittest.TestCase):
    def _write_complete_game_pack_fixture(self, root):
        story = root / "story.jsonl"
        write_story_index(
            story,
            {"game": "Example"},
            [
                {
                    "record_type": "line",
                    "line_id": "game:1",
                    "chapter": "1",
                    "sequence": 1,
                    "speaker": "Ada",
                    "text": "Hello",
                    "kind": "dialogue",
                }
            ],
        )
        voice_wav = root / "voices" / "ada.wav"
        voice_wav.parent.mkdir()
        voice_wav.write_bytes(b"voice WAV fixture")
        voice_manifest = root / "voice-manifest.json"
        write_voice_manifest(
            voice_manifest,
            {
                "version": 2,
                "voices": [
                    {
                        "character": "Ada",
                        "speaker": "ada-v1",
                        "references": ["voices/ada.wav"],
                    }
                ],
            },
        )
        generated_wav = root / "generated" / "game-1.wav"
        generated_wav.parent.mkdir()
        generated_wav.write_bytes(b"generated WAV fixture")
        generated_manifest = root / "generated-audio.json"
        write_generated_audio_manifest(
            generated_manifest,
            {},
            [
                {
                    "line_id": "game:1",
                    "text_sha256": text_sha256("Hello"),
                    "audio": "generated/game-1.wav",
                    "audio_format": "wav-pcm16-mono",
                    "audio_sha256": sha256_file(generated_wav),
                    "sample_rate": 24_000,
                    "sample_count": 10,
                }
            ],
        )
        manifest = root / "game-pack.json"
        pack = write_game_pack(
            manifest,
            {
                "game": {"id": "example", "version": "1.2.3"},
                "producers": [{"name": "fixture-builder", "version": "2.0"}],
                "created_at": "2026-08-16T12:00:00+03:00",
                "org.example.provenance": {"source": "synthetic"},
            },
            {
                "story_index": story,
                "voice_manifest": voice_manifest,
                "generated_audio": generated_manifest,
            },
        )
        return pack, manifest, voice_wav, generated_wav

    def test_shared_schema_versions_require_json_integers(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            pack, manifest, _voice, _generated = self._write_complete_game_pack_fixture(root)
            queue = write_voice_generation_queue(root / "queue.jsonl", {}, [])
            sequence = root / "sequence.json"
            write_live_sequence_plan(
                sequence,
                {
                    "game_id": "example",
                    "producer": {"name": "fixture", "version": "1"},
                    "source_extract_sha256": "1" * 64,
                    "chapters": [
                        {
                            "chapter": "1",
                            "entry_event_ids": ["event-1"],
                            "events": [
                                {
                                    "event_id": "event-1",
                                    "sequence": 1,
                                    "kind": "speech",
                                    "line_id": "game:1",
                                    "control": "terminal",
                                    "successors": [],
                                }
                            ],
                        }
                    ],
                },
                pack.story_index.path,
            )
            readers = (
                (pack.story_index.path, load_story_index, StoryIndexError, True, "schema_version"),
                (
                    queue,
                    load_voice_generation_queue,
                    VoiceGenerationQueueError,
                    True,
                    "schema_version",
                ),
                (
                    pack.voice_manifest.path,
                    load_voice_manifest,
                    VoiceManifestError,
                    False,
                    "version",
                ),
                (
                    pack.generated_audio.path,
                    load_generated_audio_manifest,
                    GeneratedAudioManifestError,
                    False,
                    "schema_version",
                ),
                (
                    sequence,
                    lambda path: load_live_sequence_plan(path, pack.story_index.path),
                    LiveSequencePlanError,
                    False,
                    "schema_version",
                ),
                (manifest, load_game_pack, GamePackError, False, "schema_version"),
            )
            for path, reader, error, jsonl, field in readers:
                lines = path.read_text(encoding="utf-8").splitlines()
                original = json.loads(lines[0] if jsonl else "\n".join(lines))
                # Every negative case changes only the version of a valid artifact.
                reader(path)
                for invalid in (True, False, 1.0, 2.0, "1", "2", [], {}):
                    with self.subTest(artifact=path.name, version=invalid):
                        altered = {**original, field: invalid}
                        payload = json.dumps(altered)
                        if jsonl:
                            payload = "\n".join([payload, *lines[1:]]) + "\n"
                        path.write_text(payload, encoding="utf-8")
                        with self.assertRaisesRegex(error, "Unsupported .*version"):
                            reader(path)
                path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                reader(path)

    def test_unversioned_voice_manifest_keeps_explicit_legacy_policy(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.json"
            path.write_text(json.dumps({"voices": []}), encoding="utf-8")
            self.assertEqual(load_voice_manifest(path)[1], ())
            with self.assertRaisesRegex(VoiceManifestError, "requires version 2"):
                load_voice_manifest(path, allow_legacy=False)

    def test_game_pack_document_round_trip_returns_resolved_typed_paths(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            pack, manifest, voice_wav, generated_wav = self._write_complete_game_pack_fixture(root)
            document = json.loads(manifest.read_text(encoding="utf-8"))

        self.assertEqual(document["schema"], GAME_PACK_SCHEMA)
        self.assertEqual(document["schema_version"], GAME_PACK_SCHEMA_VERSION)
        self.assertEqual(pack.game_id, "example")
        self.assertEqual(pack.producers[0].name, "fixture-builder")
        self.assertEqual(pack.story_index.path.name, "story.jsonl")
        self.assertEqual(pack.voice_wavs[0].path, voice_wav.resolve())
        self.assertEqual(pack.generated_wavs[0].path, generated_wav.resolve())
        self.assertEqual(pack.extensions["org.example.provenance"]["source"], "synthetic")

    def test_game_pack_generated_audio_component_is_optional(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            complete, _manifest, _voice_wav, _generated_wav = (
                self._write_complete_game_pack_fixture(root)
            )
            pack = write_game_pack(
                root / "minimal-game-pack.json",
                {
                    "game": {"id": "example", "version": "1.2.3"},
                    "producers": [{"name": "fixture-builder", "version": "2.0"}],
                    "created_at": "2026-08-16T12:00:00Z",
                },
                {
                    "story_index": complete.story_index.path,
                    "voice_manifest": complete.voice_manifest.path,
                },
            )

        self.assertIsNone(pack.generated_audio)
        self.assertEqual(pack.generated_wavs, ())

    def test_game_pack_v2_binds_and_validates_live_sequence_plan(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            complete, _manifest, _voice_wav, _generated_wav = (
                self._write_complete_game_pack_fixture(root)
            )
            sequence_path = root / "live-sequence.json"
            write_live_sequence_plan(
                sequence_path,
                {
                    "game_id": "example",
                    "producer": {"name": "fixture-builder", "version": "2.0"},
                    "source_extract_sha256": "1" * 64,
                    "chapters": [
                        {
                            "chapter": "1",
                            "entry_event_ids": ["event-1"],
                            "events": [
                                {
                                    "event_id": "event-1",
                                    "sequence": 1,
                                    "kind": "speech",
                                    "line_id": "game:1",
                                    "control": "terminal",
                                    "successors": [],
                                }
                            ],
                        }
                    ],
                },
                complete.story_index.path,
            )

            pack = write_game_pack(
                root / "sequence-game-pack.json",
                {
                    "game": {"id": "example", "version": "1.2.3"},
                    "producers": [{"name": "fixture-builder", "version": "2.0"}],
                    "created_at": "2026-08-29T12:00:00Z",
                },
                {
                    "story_index": complete.story_index.path,
                    "voice_manifest": complete.voice_manifest.path,
                    "live_sequence_plan": sequence_path,
                },
            )
            document = json.loads(pack.manifest_path.read_text(encoding="utf-8"))

            self.assertEqual(pack.schema_version, 2)
            self.assertEqual(pack.live_sequence_plan.path, sequence_path.resolve())
            self.assertIn("live_sequence_plan", document["components"])
            sequence_path.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(GamePackError, "checksum does not match"):
                load_game_pack(pack.manifest_path)

    def test_game_pack_loader_retains_schema_v1_compatibility(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            pack, manifest, _voice_wav, _generated_wav = self._write_complete_game_pack_fixture(
                root
            )
            document = json.loads(manifest.read_text(encoding="utf-8"))
            document["schema_version"] = 1
            manifest.write_text(json.dumps(document), encoding="utf-8")

            loaded = load_game_pack(manifest)

        self.assertEqual(loaded.schema_version, 1)
        self.assertIsNone(loaded.live_sequence_plan)

    def test_schema_v1_rejects_v2_live_sequence_component(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            _pack, manifest, _voice_wav, _generated_wav = self._write_complete_game_pack_fixture(
                root
            )
            document = json.loads(manifest.read_text(encoding="utf-8"))
            document["schema_version"] = 1
            document["components"]["live_sequence_plan"] = document["components"]["story_index"]
            manifest.write_text(json.dumps(document), encoding="utf-8")

            with self.assertRaisesRegex(GamePackError, "Unsupported game-pack component"):
                load_game_pack(manifest)

    def test_game_pack_rejects_tampered_and_undeclared_referenced_files(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            _pack, manifest, voice_wav, _generated_wav = self._write_complete_game_pack_fixture(
                root
            )
            voice_wav.write_bytes(b"tampered")
            with self.assertRaisesRegex(GamePackError, "checksum does not match"):
                load_game_pack(manifest)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            _pack, manifest, _voice_wav, _generated_wav = self._write_complete_game_pack_fixture(
                root
            )
            document = json.loads(manifest.read_text(encoding="utf-8"))
            document["components"]["voice_wavs"] = []
            manifest.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaisesRegex(GamePackError, "not declared"):
                load_game_pack(manifest)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            _pack, manifest, _voice_wav, _generated_wav = self._write_complete_game_pack_fixture(
                root
            )
            document = json.loads(manifest.read_text(encoding="utf-8"))
            document["components"]["generated_audio"]["wavs"] = []
            manifest.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaisesRegex(GamePackError, "not declared"):
                load_game_pack(manifest)

    def test_game_pack_rejects_extra_declared_wav(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            _pack, manifest, _voice_wav, _generated_wav = self._write_complete_game_pack_fixture(
                root
            )
            document = json.loads(manifest.read_text(encoding="utf-8"))
            document["components"]["voice_wavs"].append(
                document["components"]["generated_audio"]["wavs"][0]
            )
            manifest.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaisesRegex(GamePackError, "not referenced"):
                load_game_pack(manifest)

    def test_game_pack_rejects_unsafe_paths_unknown_core_fields_and_components(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            _pack, manifest, _voice_wav, _generated_wav = self._write_complete_game_pack_fixture(
                root
            )
            original = json.loads(manifest.read_text(encoding="utf-8"))
            unsafe = json.loads(json.dumps(original))
            unsafe["components"]["story_index"]["path"] = "../story.jsonl"
            manifest.write_text(json.dumps(unsafe), encoding="utf-8")
            with self.assertRaisesRegex(GamePackError, "safe relative path"):
                load_game_pack(manifest)

            absolute = json.loads(json.dumps(original))
            absolute["components"]["story_index"]["path"] = str(root / "story.jsonl")
            manifest.write_text(json.dumps(absolute), encoding="utf-8")
            with self.assertRaisesRegex(GamePackError, "safe relative path"):
                load_game_pack(manifest)

            unknown_field = json.loads(json.dumps(original))
            unknown_field["producer_notes"] = "not namespaced"
            manifest.write_text(json.dumps(unknown_field), encoding="utf-8")
            with self.assertRaisesRegex(GamePackError, "Unsupported game-pack field"):
                load_game_pack(manifest)

            unknown_component = json.loads(json.dumps(original))
            unknown_component["components"]["subtitles"] = original["components"]["story_index"]
            manifest.write_text(json.dumps(unknown_component), encoding="utf-8")
            with self.assertRaisesRegex(GamePackError, "Unsupported game-pack component"):
                load_game_pack(manifest)

    def test_game_pack_rejects_invalid_metadata_and_missing_required_component(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            story = root / "story.jsonl"
            story.write_text("unused", encoding="utf-8")
            with self.assertRaisesRegex(GamePackError, "missing required component"):
                write_game_pack(
                    root / "game-pack.json",
                    {
                        "game": {"id": "example", "version": "1"},
                        "producers": [{"name": "test", "version": "1"}],
                        "created_at": "2026-08-16T12:00:00",
                    },
                    {"story_index": story},
                )

        with TemporaryDirectory() as directory:
            root = Path(directory)
            _pack, manifest, _voice_wav, _generated_wav = self._write_complete_game_pack_fixture(
                root
            )
            document = json.loads(manifest.read_text(encoding="utf-8"))
            document["created_at"] = "2026-08-16T12:00:00"
            manifest.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaisesRegex(GamePackError, "timezone"):
                load_game_pack(manifest)

    def test_game_pack_artifact_checksums_bind_and_validate_portable_paths(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            story = root / "story" / "index.jsonl"
            voices = root / "voices" / "manifest.json"
            story.parent.mkdir()
            voices.parent.mkdir()
            story.write_bytes(b"story index")
            voices.write_bytes(b"voice manifest")

            bindings = create_game_pack_artifact_bindings(
                root,
                {
                    "voice_manifest": voices,
                    "story_index": story,
                },
            )
            bindings["voice_manifest"]["producer_field"] = "preserved compatibility"
            validated = validate_game_pack_artifact_bindings(
                root,
                bindings,
                required=("story_index", "voice_manifest"),
            )

        self.assertEqual(list(bindings), ["story_index", "voice_manifest"])
        self.assertEqual(bindings["story_index"]["path"], "story/index.jsonl")
        self.assertEqual(
            bindings["story_index"]["sha256"], hashlib.sha256(b"story index").hexdigest()
        )
        self.assertEqual(
            [(entry.name, entry.path.name) for entry in validated],
            [("story_index", "index.jsonl"), ("voice_manifest", "manifest.json")],
        )

    def test_game_pack_artifact_checksum_rejects_modified_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            story = root / "story.jsonl"
            story.write_bytes(b"original")
            bindings = create_game_pack_artifact_bindings(root, {"story_index": story})
            story.write_bytes(b"modified")

            with self.assertRaisesRegex(GamePackError, "checksum does not match"):
                validate_game_pack_artifact_bindings(root, bindings)

    def test_game_pack_artifact_checksum_rejects_unsafe_or_missing_bindings(self):
        digest = hashlib.sha256(b"outside").hexdigest()
        with TemporaryDirectory() as directory:
            root = Path(directory) / "pack"
            root.mkdir()
            outside = root.parent / "outside.json"
            outside.write_bytes(b"outside")
            with self.assertRaisesRegex(GamePackError, "leaves the pack directory"):
                create_game_pack_artifact_bindings(root, {"story_index": outside})
            with self.assertRaisesRegex(GamePackError, "safe relative path"):
                validate_game_pack_artifact_bindings(
                    root,
                    {"story_index": {"path": "../outside", "sha256": digest}},
                )
            with self.assertRaisesRegex(GamePackError, "missing required"):
                validate_game_pack_artifact_bindings(
                    root,
                    {"story_index": {"path": "story.jsonl", "sha256": digest}},
                    required=("story_index", "voice_manifest"),
                )

    def test_game_pack_artifact_checksum_rejects_malformed_digest(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            story = root / "story.jsonl"
            story.write_bytes(b"story")

            with self.assertRaisesRegex(GamePackError, "lowercase SHA-256"):
                validate_game_pack_artifact_bindings(
                    root,
                    {"story_index": {"path": "story.jsonl", "sha256": "ABC"}},
                )

    def test_pcm16_wav_round_trip_and_probe(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "audio.wav"
            write_pcm16_wav(path, [-1.0, -0.5, 0.0, 0.5, 1.0], 24_000)
            samples, info = read_pcm16_mono_wav(path)
            probed = probe_pcm16_mono_wav(path)

        self.assertEqual(PCM16_MONO_WAV_FORMAT, "wav-pcm16-mono")
        self.assertEqual(len(samples), 5)
        self.assertEqual(info.sample_rate, 24_000)
        self.assertEqual(info.sample_count, 5)
        self.assertEqual(probed, info)
        self.assertAlmostEqual(info.peak, 32767 / 32768)

    def test_pcm16_peak_matches_scalar_with_and_without_numpy(self):
        for values in (
            (),
            (0,),
            (32,),
            (-33,),
            (32767,),
            (-32768,),
            (-32768, 32767),
            (-9, 15, -12),
        ):
            with self.subTest(values=values):
                with io.BytesIO() as stream:
                    with wave.open(stream, "wb") as output:
                        output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                        output.writeframes(struct.pack(f"={len(values)}h", *values))
                    payload = stream.getvalue()
                samples, info = read_pcm16_mono_wav(io.BytesIO(payload))
                self.assertEqual(tuple(samples), values)
                self.assertEqual(info.peak, max(map(abs, values), default=0) / 32768)
                self.assertIs(type(info.peak), float)
                with patch.dict("sys.modules", {"numpy": None}):
                    self.assertEqual(read_pcm16_mono_wav(io.BytesIO(payload)), (samples, info))

    def test_pcm16_probe_uses_the_frame_buffer_without_copying_samples(self):
        import numpy as np

        with io.BytesIO() as stream:
            with wave.open(stream, "wb") as output:
                output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                output.writeframes(struct.pack("=hh", -32768, 32767))
            stream.seek(0)
            with (
                patch("vntts_artifacts.audio.array", side_effect=AssertionError),
                patch.object(np, "frombuffer", wraps=np.frombuffer) as view,
            ):
                self.assertEqual(probe_pcm16_mono_wav(stream).peak, 1.0)
                view.assert_called_once_with(struct.pack("=hh", -32768, 32767), dtype=np.int16)

    def test_pcm16_wav_borrowed_inputs_match_paths_and_stay_open(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "audio.wav"
            write_pcm16_wav(path, [-0.5, 0.0, 0.5], 24_000)
            expected_samples, expected_info = read_pcm16_mono_wav(path=path)
            for read in (read_pcm16_mono_wav, probe_pcm16_mono_wav):
                for kind in ("memory", "file", "offset"):
                    with self.subTest(reader=read.__name__, kind=kind):
                        payload = path.read_bytes()
                        stream = (
                            path.open("rb")
                            if kind == "file"
                            else io.BytesIO(b"prefix" + payload if kind == "offset" else payload)
                        )
                        with stream:
                            if kind == "offset":
                                stream.seek(6)
                            actual = read(path=stream)
                            expected = (
                                (expected_samples, expected_info)
                                if read is read_pcm16_mono_wav
                                else expected_info
                            )
                            self.assertEqual(actual, expected)
                            self.assertFalse(stream.closed)
            self.assertEqual(read_pcm16_mono_wav(str(path)), (expected_samples, expected_info))

    def test_pcm16_wav_borrowed_inputs_keep_format_errors_and_ownership(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "audio.wav"
            write_pcm16_wav(path, [-0.5, 0.5], 24_000)
            complete = path.read_bytes()
            invalid = (
                (b"not WAV", "unreadable WAV"),
                (complete[:-1], "incomplete"),
                (complete[:-2], "incomplete"),
            )
            with io.BytesIO() as stream:
                with wave.open(stream, "wb") as output:
                    output.setnchannels(2)
                    output.setsampwidth(2)
                    output.setframerate(24_000)
                    output.writeframes(b"\0" * 8)
                invalid += ((stream.getvalue(), "mono 16-bit"),)
            for read in (read_pcm16_mono_wav, probe_pcm16_mono_wav):
                for payload, message in invalid:
                    with self.subTest(reader=read.__name__, message=message, size=len(payload)):
                        with io.BytesIO(payload) as stream:
                            with self.assertRaisesRegex(Pcm16MonoWavError, message):
                                read(stream)
                            self.assertFalse(stream.closed)

    def test_pcm16_wav_probe_rejects_stereo(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "stereo.wav"
            with wave.open(str(path), "wb") as output:
                output.setnchannels(2)
                output.setsampwidth(2)
                output.setframerate(24_000)
                output.writeframes(b"\0" * 8)
            with self.assertRaisesRegex(Pcm16MonoWavError, "mono 16-bit"):
                probe_pcm16_mono_wav(path)

    def test_pcm16_wav_reader_rejects_truncated_sample_data(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "truncated.wav"
            with wave.open(str(path), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(24_000)
                output.writeframes(b"\0" * 4)
            complete = path.read_bytes()
            for missing_bytes in (1, 2):
                path.write_bytes(complete[:-missing_bytes])
                for read in (read_pcm16_mono_wav, probe_pcm16_mono_wav):
                    with self.subTest(missing_bytes=missing_bytes, read=read.__name__):
                        with self.assertRaisesRegex(Pcm16MonoWavError, "incomplete"):
                            read(path)

    def test_pcm16_wav_writer_rejects_multichannel_shapes(self):
        import numpy as np

        invalid_samples = {
            "stereo-channels-first": np.zeros((2, 8), dtype=np.float32),
            "frames-by-channels": np.zeros((8, 2), dtype=np.float32),
        }
        with TemporaryDirectory() as directory:
            for name, samples in invalid_samples.items():
                with self.subTest(name=name):
                    path = Path(directory) / f"{name}.wav"
                    with self.assertRaisesRegex(Pcm16MonoWavError, "one-dimensional"):
                        write_pcm16_wav(path, samples, 24_000)
                    self.assertFalse(path.exists())

    def test_pcm16_wav_writer_rejects_nonfinite_samples(self):
        import numpy as np

        with TemporaryDirectory() as directory:
            for value in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(value=value):
                    path = Path(directory) / "nonfinite.wav"
                    with self.assertRaisesRegex(Pcm16MonoWavError, "finite"):
                        write_pcm16_wav(path, np.array([0.0, value], dtype=np.float32), 24_000)
                    self.assertFalse(path.exists())

    def test_pcm16_wav_writer_rejects_non_float_samples(self):
        import numpy as np

        with TemporaryDirectory() as directory:
            for dtype in (np.int16, np.bool_):
                with self.subTest(dtype=dtype):
                    path = Path(directory) / "non-float.wav"
                    with self.assertRaisesRegex(Pcm16MonoWavError, "float array"):
                        write_pcm16_wav(path, np.array([0, 1], dtype=dtype), 24_000)
                    self.assertFalse(path.exists())

    def test_pcm16_wav_writer_rejects_invalid_sample_rates(self):
        invalid_sample_rates = (0, -1, True, False, 24_000.0, "24000", 2**31, 2**32 - 1, 2**32)
        with TemporaryDirectory() as directory:
            for sample_rate in invalid_sample_rates:
                with self.subTest(sample_rate=sample_rate):
                    path = Path(directory) / "invalid-rate.wav"
                    with self.assertRaisesRegex(Pcm16MonoWavError, "sample rate"):
                        write_pcm16_wav(path, [0.0], sample_rate)
                    self.assertFalse(path.exists())

    def test_pcm16_wav_writer_sample_rate_boundary_preserves_destination(self):
        import numpy as np

        with TemporaryDirectory() as directory:
            path = Path(directory) / "audio.wav"
            maximum_rate = np.int64(0xFFFFFFFF // 2)
            write_pcm16_wav(path, [0.0, 0.5], maximum_rate)
            original = path.read_bytes()
            samples, info = read_pcm16_mono_wav(path)
            self.assertEqual(info.sample_rate, maximum_rate)
            self.assertEqual(list(samples), [0, 16384])
            with self.assertRaisesRegex(Pcm16MonoWavError, "sample rate"):
                write_pcm16_wav(path, [1.0], maximum_rate + 1)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_text_hash_is_shared_across_contracts(self):
        self.assertEqual(text_sha256("Hello"), shared_text_sha256("Hello"))

    def test_story_index_round_trip_preserves_producer_extensions(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "story.jsonl"
            write_story_index(
                path,
                {"game": "Example"},
                [ProducerLine("line", "game:1", "1", 1, "Ada", "Hello", "dialogue", "x")],
            )
            metadata, lines = load_story_index(path)
            raw_line = json.loads(path.read_text(encoding="utf-8").splitlines()[1])
        self.assertEqual(metadata["schema"], "vntts.story-index")
        self.assertEqual(lines[0].line_id, "game:1")
        self.assertEqual(raw_line["producer_field"], "x")

    def test_story_index_loads_canonical_source_audio_metadata(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "story.jsonl"
            write_story_index(
                path,
                {"game": "Example"},
                [
                    {
                        "record_type": "line",
                        "line_id": "game:1",
                        "chapter": "1",
                        "sequence": 1,
                        "speaker": "Ada",
                        "text": "Hello",
                        "kind": "dialogue",
                        "source_audio_status": "available",
                        "source_audio_id": "voice-7",
                    }
                ],
            )
            _metadata, lines = load_story_index(path)

        self.assertEqual(lines[0].source_audio_status, "available")
        self.assertEqual(lines[0].source_audio_id, "voice-7")

    def test_story_index_maps_legacy_extractor_audio_metadata(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "story.jsonl"
            write_story_index(
                path,
                {"game": "Example"},
                [
                    {
                        "record_type": "line",
                        "line_id": "game:1",
                        "chapter": "1",
                        "sequence": 1,
                        "speaker": "Ada",
                        "text": "Hello",
                        "kind": "dialogue",
                        "audio_status": "installed",
                        "source_voice_id": "voice-7",
                    }
                ],
            )
            _metadata, lines = load_story_index(path)

        self.assertEqual(lines[0].source_audio_status, "available")
        self.assertEqual(lines[0].source_audio_id, "voice-7")

    def test_story_index_validates_and_preserves_collections(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "story.jsonl"
            metadata, lines = load_story_index(
                write_story_index(
                    path,
                    {
                        "game": "Example",
                        "collections": [
                            {
                                "collection_id": "main-story",
                                "title": "Main Story",
                                "kind": "story",
                                "order": 1,
                                "producer_field": "preserved",
                            }
                        ],
                    },
                    [
                        {
                            "record_type": "line",
                            "line_id": "game:1",
                            "chapter": "1",
                            "sequence": 1,
                            "speaker": "Ada",
                            "text": "Hello",
                            "collection_id": "main-story",
                        }
                    ],
                )
            )

        self.assertEqual(lines[0].collection_id, "main-story")
        self.assertEqual(metadata["collections"][0]["producer_field"], "preserved")

    def test_story_index_rejects_unknown_or_duplicate_collection_ids(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "story.jsonl"
            record = {
                "record_type": "line",
                "line_id": "game:1",
                "chapter": "1",
                "sequence": 1,
                "speaker": "Ada",
                "text": "Hello",
                "collection_id": "missing",
            }
            with self.assertRaisesRegex(StoryIndexError, "not declared"):
                write_story_index(
                    path,
                    {
                        "collections": [
                            {
                                "collection_id": "main",
                                "title": "Main",
                                "kind": "story",
                                "order": 1,
                            }
                        ]
                    },
                    [record],
                )
            with self.assertRaisesRegex(StoryIndexError, "not declared"):
                write_story_index(path, {}, [record])
            with self.assertRaisesRegex(StoryIndexError, "Duplicate"):
                write_story_index(
                    path,
                    {
                        "collections": [
                            {
                                "collection_id": "main",
                                "title": "Main",
                                "kind": "story",
                                "order": 1,
                            },
                            {
                                "collection_id": "main",
                                "title": "Other",
                                "kind": "story",
                                "order": 2,
                            },
                        ]
                    },
                    [],
                )
            with self.assertRaisesRegex(StoryIndexError, "non-empty title"):
                write_story_index(
                    path,
                    {
                        "collections": [
                            {
                                "collection_id": "main",
                                "title": "",
                                "kind": "story",
                                "order": 1,
                            }
                        ]
                    },
                    [],
                )
            with self.assertRaisesRegex(StoryIndexError, "order must be an integer"):
                write_story_index(
                    path,
                    {
                        "collections": [
                            {
                                "collection_id": "main",
                                "title": "Main",
                                "kind": "story",
                                "order": True,
                            }
                        ]
                    },
                    [],
                )

    def test_voice_manifest_upsert_is_readable_by_consumer(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            manifest = upsert_voice_manifest_entry(
                {"version": 2, "voices": []},
                {
                    "character": "Ada",
                    "speaker": "ada-v1",
                    "aliases": ["A.D.A."],
                    "references": ["references/ada.wav"],
                },
            )
            write_voice_manifest(path, manifest)
            _document, entries = load_voice_manifest(path)
        self.assertEqual(entries[0].references, ("references/ada.wav",))

    def test_voice_manifest_rejects_duplicate_normalized_aliases(self):
        with self.assertRaisesRegex(VoiceManifestError, "Duplicate voice"):
            write_voice_manifest(
                Path("unused.json"),
                {
                    "version": 2,
                    "voices": [
                        {"character": "Ada", "speaker": "ada-v1"},
                        {
                            "character": "Other",
                            "speaker": "other-v1",
                            "aliases": ["A.D.A"],
                        },
                    ],
                },
            )

    def test_voice_manifest_rejects_escaping_and_symlinked_references(self):
        for reference in ("/tmp/outside.wav", "../outside.wav", "audio\\clip.wav"):
            with self.subTest(reference=reference):
                with self.assertRaisesRegex(VoiceManifestError, "reference"):
                    write_voice_manifest(
                        Path("unused.json"),
                        {
                            "version": 2,
                            "voices": [
                                {
                                    "character": "Ada",
                                    "speaker": "ada-v1",
                                    "references": [reference],
                                }
                            ],
                        },
                    )

        with TemporaryDirectory() as directory:
            root = Path(directory)
            outside = root / "outside.wav"
            outside.write_bytes(b"outside")
            manifest_root = root / "manifest"
            manifest_root.mkdir()
            (manifest_root / "linked.wav").symlink_to(outside)
            manifest = manifest_root / "voices.json"
            manifest.write_text(
                json.dumps(
                    {
                        "version": 2,
                        "voices": [
                            {
                                "character": "Ada",
                                "speaker": "ada-v1",
                                "references": ["linked.wav"],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(VoiceManifestError, "symlinks"):
                load_voice_manifest(manifest)

    def test_voice_manifest_rejects_nul_before_publication_or_resolution(self):
        for field in ("reference", "references"):
            with self.subTest(field=field), TemporaryDirectory() as directory:
                reference = "bad\x00.wav"
                entry = {
                    "character": "Ada",
                    "speaker": "ada",
                    field: [reference] if field == "references" else reference,
                }
                document = {"version": 2, "voices": [entry]}
                with patch("vntts_artifacts.voice_manifest.Path") as filesystem:
                    for operation in (
                        lambda: validate_voice_manifest(document),
                        lambda: upsert_voice_manifest_entry({"voices": []}, entry),
                        lambda: write_voice_manifest("unused.json", document),
                    ):
                        with self.assertRaisesRegex(VoiceManifestError, "safe POSIX-relative"):
                            operation()
                    filesystem.assert_not_called()
                manifest = Path(directory) / "manifest.json"
                manifest.write_text(json.dumps(document), encoding="utf-8")
                with patch("vntts_artifacts.voice_manifest._validate_loaded_reference") as resolve:
                    with self.assertRaisesRegex(VoiceManifestError, "safe POSIX-relative"):
                        load_voice_manifest(manifest)
                    resolve.assert_not_called()

    def test_integrity_and_slug_helpers_are_stable(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "value"
            path.write_bytes(b"abc")
            digest = sha256_file(path)
        self.assertEqual(
            digest,
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        )
        self.assertEqual(slugify("Ms. NewBabel"), "ms-newbabel")

    def test_generated_audio_round_trip_and_exact_lookup(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "audio" / "game-1.wav"
            audio.parent.mkdir()
            audio.write_bytes(b"synthetic audio fixture")
            manifest = root / "generated-audio.json"
            write_generated_audio_manifest(
                manifest,
                {"game": "Example", "language": "en"},
                [
                    {
                        "line_id": "game:1",
                        "text_sha256": text_sha256("Hello"),
                        "audio": "audio/game-1.wav",
                        "audio_format": "wav-pcm16-mono",
                        "audio_sha256": sha256_file(audio),
                        "sample_rate": 24_000,
                        "sample_count": 48_000,
                        "provider": "synthetic-test",
                    }
                ],
            )

            index = GeneratedAudioIndex.load(manifest)
            raw_entry = json.loads(manifest.read_text(encoding="utf-8"))["entries"][0]

        self.assertEqual(index.metadata["schema"], "vntts.generated-audio")
        self.assertEqual(
            index.find("game:1", text_sha256("Hello"), verify_file=False).sample_rate,
            24_000,
        )
        self.assertIsNone(index.find("game:1", text_sha256("Changed")))
        self.assertEqual(raw_entry["provider"], "synthetic-test")

    def test_generated_audio_rejects_duplicate_identity_and_unsafe_paths(self):
        entry = {
            "line_id": "game:1",
            "text_sha256": hashlib.sha256(b"Hello").hexdigest(),
            "audio": "../outside.wav",
            "audio_format": "wav-pcm16-mono",
            "audio_sha256": hashlib.sha256(b"audio").hexdigest(),
            "sample_rate": 24_000,
            "sample_count": 1,
        }
        with TemporaryDirectory() as directory:
            manifest = Path(directory) / "generated-audio.json"
            with self.assertRaisesRegex(GeneratedAudioManifestError, "safe relative"):
                write_generated_audio_manifest(manifest, {}, [entry])

            safe_entry = {**entry, "audio": "audio.wav"}
            with self.assertRaisesRegex(GeneratedAudioManifestError, "Duplicate"):
                write_generated_audio_manifest(manifest, {}, [safe_entry, safe_entry])

    def test_legacy_generated_audio_index_rejects_symlinked_audio(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            external = root / "outside.wav"
            external.write_bytes(b"audio")
            manifest_root = root / "manifest"
            manifest_root.mkdir()
            link = manifest_root / "linked.wav"
            link.symlink_to(external)
            manifest = manifest_root / "generated-audio.json"
            manifest.write_text(
                json.dumps(
                    {
                        "schema": "vntts.generated-audio",
                        "schema_version": 1,
                        "entry_count": 1,
                        "entries": [
                            {
                                "line_id": "game:1",
                                "text_sha256": text_sha256("Hello"),
                                "audio": "linked.wav",
                                "audio_format": "wav-pcm16-mono",
                                "audio_sha256": sha256_file(external),
                                "sample_rate": 24_000,
                                "sample_count": 1,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(GeneratedAudioManifestError, "without symlinks"):
                GeneratedAudioIndex.load(manifest)

    def test_generated_audio_lookup_rejects_modified_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "line.wav"
            audio.write_bytes(b"original")
            manifest = root / "generated-audio.json"
            write_generated_audio_manifest(
                manifest,
                {},
                [
                    {
                        "line_id": "game:1",
                        "text_sha256": text_sha256("Hello"),
                        "audio": "line.wav",
                        "audio_format": "wav-pcm16-mono",
                        "audio_sha256": sha256_file(audio),
                        "sample_rate": 24_000,
                        "sample_count": 1,
                    }
                ],
            )
            index = GeneratedAudioIndex.load(manifest)
            audio.write_bytes(b"modified")

            self.assertIsNone(index.find("game:1", text_sha256("Hello")))

    def test_story_index_rejects_text_hash_drift(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "story.jsonl"
            path.write_text(
                json.dumps(
                    {
                        "record_type": "metadata",
                        "schema": "vntts.story-index",
                        "schema_version": 1,
                        "line_count": 1,
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "record_type": "line",
                        "line_id": "game:1",
                        "chapter": "1",
                        "sequence": 1,
                        "speaker": "Ada",
                        "text": "Hello",
                        "text_sha256": "0" * 64,
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(StoryIndexError, "text_sha256"):
                load_story_index(path)


if __name__ == "__main__":
    unittest.main()
