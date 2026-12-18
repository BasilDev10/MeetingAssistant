"""Live speech-to-text with Azure AI Speech (continuous recognition from a PCM push stream)."""
from __future__ import annotations

import threading
import time
from typing import Callable

try:
    import azure.cognitiveservices.speech as speechsdk
except ImportError:  # pragma: no cover
    speechsdk = None


class AzureTranscriber:
    """Turns a 16 kHz mono PCM stream into text. Restarts itself after network errors."""

    def __init__(
        self,
        key: str,
        region: str,
        languages: list[str],
        phrases: list[str],
        on_partial: Callable[[str], None],
        on_final: Callable[[str, str], None],
        on_status: Callable[[str, str], None],
        name: str = "",
    ):
        if speechsdk is None:
            raise RuntimeError("azure-cognitiveservices-speech is not installed. Run setup.bat first.")
        self.key = key
        self.region = region
        self.languages = languages or ["en-US"]
        self.phrases = phrases
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_status = on_status  # (state, message): "connected" | "error" | "fatal"
        self.name = name
        self._lock = threading.Lock()
        self._stream = None
        self._recognizer = None
        self._closing = False
        self._failures = 0
        self._generation = 0

    # ---- public -------------------------------------------------------------------------
    def start(self) -> None:
        self._closing = False
        self._open()

    def write(self, pcm: bytes) -> None:
        with self._lock:
            stream = self._stream
        if stream is not None:
            try:
                stream.write(pcm)
            except Exception:
                pass

    def stop(self) -> None:
        self._closing = True
        with self._lock:
            stream, recognizer = self._stream, self._recognizer
            self._stream = self._recognizer = None
        self._shutdown(stream, recognizer)

    # ---- internals ----------------------------------------------------------------------
    def _open(self) -> None:
        config = speechsdk.SpeechConfig(subscription=self.key, region=self.region)
        stream_format = speechsdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        stream = speechsdk.audio.PushAudioInputStream(stream_format=stream_format)
        audio_config = speechsdk.audio.AudioConfig(stream=stream)
        if len(self.languages) > 1:
            # Detect the language continuously, so a meeting can switch between e.g. Arabic and English.
            config.set_property(speechsdk.PropertyId.SpeechServiceConnection_LanguageIdMode, "Continuous")
            auto = speechsdk.languageconfig.AutoDetectSourceLanguageConfig(languages=self.languages)
            recognizer = speechsdk.SpeechRecognizer(
                speech_config=config, audio_config=audio_config, auto_detect_source_language_config=auto
            )
        else:
            config.speech_recognition_language = self.languages[0]
            recognizer = speechsdk.SpeechRecognizer(speech_config=config, audio_config=audio_config)

        if self.phrases:
            try:
                phrase_list = speechsdk.PhraseListGrammar.from_recognizer(recognizer)
                for phrase in self.phrases:
                    phrase_list.addPhrase(phrase)
            except Exception as exc:
                print(f"[stt-{self.name}] custom words not applied: {exc}")

        self._generation += 1
        gen = self._generation
        recognizer.recognizing.connect(lambda evt: self._on_recognizing(evt, gen))
        recognizer.recognized.connect(lambda evt: self._on_recognized(evt, gen))
        recognizer.canceled.connect(lambda evt: self._on_canceled(evt, gen))
        recognizer.session_started.connect(lambda evt: self._on_session_started(gen))

        with self._lock:
            self._stream, self._recognizer = stream, recognizer
        recognizer.start_continuous_recognition_async().get()

    def _shutdown(self, stream, recognizer) -> None:
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
        if recognizer is not None:
            try:
                recognizer.stop_continuous_recognition_async().get()
            except Exception:
                pass

    def _language(self, result) -> str:
        if len(self.languages) == 1:
            return self.languages[0]
        try:
            return speechsdk.AutoDetectSourceLanguageResult(result).language or ""
        except Exception:
            return ""

    def _on_session_started(self, gen: int) -> None:
        if gen == self._generation:
            self._failures = 0
            self.on_status("connected", "")

    def _on_recognizing(self, evt, gen: int) -> None:
        if gen == self._generation and evt.result.text:
            self.on_partial(evt.result.text)

    def _on_recognized(self, evt, gen: int) -> None:
        if gen != self._generation:
            return
        result = evt.result
        if result.reason == speechsdk.ResultReason.RecognizedSpeech and result.text.strip():
            self.on_final(result.text.strip(), self._language(result))

    def _on_canceled(self, evt, gen: int) -> None:
        if gen != self._generation or self._closing:
            return
        details = evt.cancellation_details
        if details.reason != speechsdk.CancellationReason.Error:
            return
        message = details.error_details or str(details.code)
        lowered = message.lower()
        if any(s in lowered for s in ("429", "too many requests", "quota", "concurren")):
            # The free F0 tier allows one live recognition at a time; the app uses two (Others + Me).
            self.on_status("limit", "Azure Speech refused this channel: too many at once. The free F0 tier "
                                    "allows only one channel, so turn off 'Transcribe my microphone' in Settings "
                                    "and press Stop/Start, or use the Standard S0 tier.")
            return
        if "401" in lowered or "403" in lowered or "authentication" in lowered:
            self.on_status("fatal", "Azure Speech rejected the key or region. Check AZURE_SPEECH_KEY and "
                                    "AZURE_SPEECH_REGION in .env, then restart.")
            return
        self._failures += 1
        delay = min(30, 2 ** min(self._failures, 5))
        self.on_status("error", f"Speech service problem ({message.strip()[:160]}). Reconnecting in {delay}s...")
        threading.Thread(target=self._restart, args=(delay, gen), daemon=True).start()

    def _restart(self, delay: float, gen: int) -> None:
        time.sleep(delay)
        if self._closing or gen != self._generation:
            return
        with self._lock:
            stream, recognizer = self._stream, self._recognizer
            self._stream = self._recognizer = None
        self._shutdown(stream, recognizer)
        if self._closing:
            return
        try:
            self._open()
        except Exception as exc:
            self.on_status("error", f"Could not reconnect to Azure Speech: {exc}")
            threading.Thread(target=self._restart, args=(min(30, delay * 2), self._generation), daemon=True).start()
