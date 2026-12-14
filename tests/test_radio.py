"""Check local radio recognition and safe tool routing. Related files: radio.py, KoreanAssistRadio.yaml."""

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from custom_components.korean_assist_agent import radio


class RadioRecognitionTests(TestCase):
    def test_channel_and_target(self):
        match = radio._recognize_radio("거실 스피커에서 KBS 쿨FM 틀어줘")
        self.assertIsNotNone(match)
        slots = {item.name: item.value for item in match.entities_list}
        self.assertEqual(slots, {"target": "거실 스피커", "channel": "kbs_cool"})

    # Match conversational particles and word orders without changing the target.
    # Related file: sentences/ko/radio/KoreanAssistRadio.yaml.
    def test_conversational_target_forms(self):
        for text in (
            "거실 스피커에 케이비에스 쿨 에프엠 틀어 줘",
            "거실에 케이비에스 쿨 에프엠 틀어 줘",
            "거실에서 케이비에스 쿨 에프엠 들려주세요",
            "거실로 케이비에스 쿨 에프엠 재생해 줘요",
            "케이비에스 쿨 에프엠을 거실에서 틀어줄래요",
            "거실에서 케이비에스 쿨 에프엠 듣고 싶어",
            "거실 케이비에스 쿨 에프엠 틀어 줘",
            "거실 스피커의 케이비에스 쿨 에프엠 재생해 줘",
        ):
            with self.subTest(text=text):
                match = radio._recognize_radio(text)
                self.assertIsNotNone(match)
                slots = {item.name: item.value for item in match.entities_list}
                self.assertEqual(slots["target"], "거실 스피커" if "스피커" in text else "거실")
                self.assertEqual(slots["channel"], "kbs_cool")

    def test_other_requests_do_not_match(self):
        self.assertIsNone(radio._recognize_radio("거실 스피커 볼륨 낮춰줘"))
        self.assertIsNone(radio._recognize_radio("거실 스피커 좋아하는 노래 틀어줘"))

    # Recognize the reported frequency requests before generic media playback.
    # Related file: sentences/ko/radio/KoreanAssistRadio.yaml.
    def test_target_without_particle_or_with_misheard_particle(self):
        for text, target in (("서재 팔십구 점 일 틀어 줘", "서재"),
                             ("소재 스피커의 팔십구 점 일 재생해 줘", "소재 스피커")):
            with self.subTest(text=text):
                match = radio._recognize_radio(text)
                self.assertIsNotNone(match)
                self.assertEqual({item.name: item.value for item in match.entities_list},
                                 {"target": target, "channel": "kbs_cool"})

    # Preserve channel identity for Hangul-only STT transcripts.
    # Related file: sentences/ko/radio/KoreanAssistRadio.yaml.
    def test_hangul_channel_names(self):
        channels = {
            "케이비에스 쿨 에프엠": "kbs_cool", "케이비에스 해피 에프엠": "kbs_happy",
            "케이비에스 클래식 에프엠": "kbs_classic", "케이비에스 일라디오": "kbs_1radio",
            "케이비에스 삼라디오": "kbs_3radio", "엠비씨 에프엠포유": "mbc_fm4u",
            "엠비씨 표준 에프엠": "mbc_fm", "에스비에스 파워 에프엠": "sbs_power",
            "에스비에스 러브 에프엠": "sbs_love", "씨비에스 음악 에프엠": "cbs_music",
            "씨비에스 표준 에프엠": "cbs_fm", "와이티엔 라디오": "ytn",
            "티비에스 라디오": "tbs", "티비엔 라디오": "tbn", "아이에프엠": "ifm",
            "케이에프엔 라디오": "kfn", "오비에스 라디오": "obs",
            "더블유비에스 라디오": "wbs", "이비에스 에프엠": "ebs",
        }
        for spoken, expected in channels.items():
            with self.subTest(channel=spoken):
                match = radio._recognize_radio(f"거실 스피커에서 {spoken} 틀어줘")
                self.assertIsNotNone(match)
                self.assertEqual({item.name: item.value for item in match.entities_list},
                                 {"target": "거실 스피커", "channel": expected})

    def test_channel_without_player_is_recognized(self):
        match = radio._recognize_radio("KBS 쿨FM 틀어줘")
        self.assertEqual({item.name: item.value for item in match.entities_list}, {"channel": "kbs_cool"})

    # Keep numeric and spoken frequency aliases aligned with the provider's channels.
    # Related file: sentences/ko/radio/KoreanAssistRadio.yaml.
    def test_frequency_channels(self):
        channels = {
            "89.1": "kbs_cool", "106.1": "kbs_happy", "93.1": "kbs_classic",
            "97.3": "kbs_1radio", "104.9": "kbs_3radio", "91.9": "mbc_fm4u",
            "95.9": "mbc_fm", "107.7": "sbs_power", "103.5": "sbs_love",
            "93.9": "cbs_music", "98.1": "cbs_fm", "94.5": "ytn", "95.1": "tbs",
            "100.5": "tbn", "90.7": "ifm", "96.1": "kfn", "99.9": "obs",
            "89.7": "wbs", "104.5": "ebs", "팔십구 점 일": "kbs_cool",
            "백칠 점 칠": "sbs_power", "구일 점 구 에프엠": "mbc_fm4u", "팔십구점일": "kbs_cool",
        }
        for spoken, channel in channels.items():
            with self.subTest(frequency=spoken):
                match = radio._recognize_radio(f"거실 스피커에서 {spoken} 틀어줘")
                self.assertIsNotNone(match)
                self.assertEqual({item.name: item.value for item in match.entities_list},
                                 {"target": "거실 스피커", "channel": channel})
        self.assertIsNone(radio._recognize_radio("거실 스피커에서 88.8 틀어줘"))


class RadioRoutingTests(IsolatedAsyncioTestCase):
    async def test_playback_requires_one_provider_and_target(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        target = SimpleNamespace(identity="media_player.living", labels=["거실 스피커"])
        request = SimpleNamespace(text="거실 스피커에서 KBS 쿨FM 틀어줘")
        call = AsyncMock(return_value=SimpleNamespace(error=False))
        with patch.object(radio, "corrected_local_targets", return_value=[target]), patch.object(radio, "async_call_local_tool", call):
            speech = await radio.async_radio_response(Hass(), request, ["korea_radio_hacs_1"], lambda: [], {})
            self.assertIn("재생을 요청했어요", speech)
            self.assertEqual(call.await_args.args[3:], ("korea_radio", {"entity_id": target.identity, "channel": "kbs_cool"}))
            call.reset_mock()
            await radio.async_radio_response(Hass(), request, ["korea_radio_hacs_1", "korea_radio_hacs_2"], lambda: [], {})
            call.assert_not_awaited()

    async def test_ambiguous_target_does_not_play(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        call = AsyncMock()
        candidates = [SimpleNamespace(identity="media_player.a"), SimpleNamespace(identity="media_player.b")]
        with patch.object(radio, "corrected_local_targets", return_value=candidates), patch.object(radio, "async_call_local_tool", call):
            speech = await radio.async_radio_response(Hass(), SimpleNamespace(text="거실 스피커에서 KBS 쿨FM 틀어줘"), ["korea_radio_hacs_1"], lambda: [], {})
            self.assertIsInstance(speech, radio.RadioQuestion)
            self.assertIn("여러 개", speech.speech)
            call.assert_not_awaited()

    async def test_missing_target_and_provider_error(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        call = AsyncMock(return_value=SimpleNamespace(error=True))
        target = SimpleNamespace(identity="media_player.living", labels=["거실 스피커"])
        with patch.object(radio, "corrected_local_targets", return_value=[target]), patch.object(radio, "async_call_local_tool", call):
            speech = await radio.async_radio_response(Hass(), SimpleNamespace(text="KBS 쿨FM 틀어줘"), ["korea_radio_hacs_1"], lambda: [], {})
            self.assertIsInstance(speech, radio.RadioQuestion)
            self.assertIn("어느 스피커", speech.speech)
            call.assert_not_awaited()
            speech = await radio.async_radio_response(Hass(), SimpleNamespace(text="거실 스피커에서 KBS 쿨FM 틀어줘"), ["korea_radio_hacs_1"], lambda: [], {})
            self.assertIn("요청하지 못했어요", speech)

    # Exercise missing channel and target across turns without touching a player.
    # Related files: radio.py, conversation.py, KoreanAssistRadio.yaml.
    async def test_follow_up_channel_then_target(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        hass = Hass()
        providers = ["korea_radio_hacs_1"]
        target = SimpleNamespace(identity="media_player.living", labels=["거실 스피커"])
        call = AsyncMock(return_value=SimpleNamespace(error=False))
        with patch.object(radio, "corrected_local_targets", return_value=[target]), patch.object(radio, "async_call_local_tool", call):
            question = await radio.async_radio_response(hass, SimpleNamespace(text="라디오 켜줘"), providers, lambda: [], {})
            self.assertEqual(question.field, "channel")
            question = await radio.async_radio_response(hass, SimpleNamespace(text="케이비에스 쿨 에프엠"), providers, lambda: [], {}, question)
            self.assertEqual(question.field, "target")
            call.assert_not_awaited()
            speech = await radio.async_radio_response(hass, SimpleNamespace(text="거실 스피커"), providers, lambda: [], {}, question)
            self.assertIn("재생을 요청했어요", speech)
            self.assertEqual(call.await_args.args[4], {"entity_id": target.identity, "channel": "kbs_cool"})

    async def test_follow_up_preserves_target_and_cancels(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        hass = Hass()
        providers = ["korea_radio_hacs_1"]
        target = SimpleNamespace(identity="media_player.living", labels=["거실 스피커"])
        call = AsyncMock(return_value=SimpleNamespace(error=False))
        with patch.object(radio, "corrected_local_targets", return_value=[target]) as resolve, patch.object(radio, "async_call_local_tool", call):
            question = await radio.async_radio_response(hass, SimpleNamespace(text="거실 스피커에서 라디오 켜줘"), providers, lambda: [], {})
            self.assertEqual(question.target, "거실 스피커")
            cancelled = await radio.async_radio_response(hass, SimpleNamespace(text="취소"), providers, lambda: [], {}, question)
            self.assertIn("취소", cancelled)
            call.assert_not_awaited()
            speech = await radio.async_radio_response(hass, SimpleNamespace(text="에프엠포유"), providers, lambda: [], {}, question)
            self.assertIn("재생을 요청했어요", speech)
            self.assertEqual(resolve.call_args.args[0], "거실 스피커")
            self.assertEqual(call.await_args.args[4]["channel"], "mbc_fm4u")

    async def test_frequency_follow_up(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        target = SimpleNamespace(identity="media_player.living", labels=["거실 스피커"])
        call = AsyncMock(return_value=SimpleNamespace(error=False))
        providers = ["korea_radio_hacs_1"]
        with patch.object(radio, "corrected_local_targets", return_value=[target]), patch.object(radio, "async_call_local_tool", call):
            question = await radio.async_radio_response(Hass(), SimpleNamespace(text="거실 스피커에서 라디오 켜줘"), providers, lambda: [], {})
            result = await radio.async_radio_response(Hass(), SimpleNamespace(text="팔십구 점 일"), providers, lambda: [], {}, question)
            self.assertIn("재생을 요청했어요", result)
            self.assertEqual(call.await_args.args[4]["channel"], "kbs_cool")

    async def test_invalid_channel_does_not_play(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        call = AsyncMock()
        with patch.object(radio, "async_call_local_tool", call):
            question = await radio.async_radio_response(Hass(), SimpleNamespace(text="라디오 켜줘"), ["korea_radio_hacs_1"], lambda: [], {})
            question = await radio.async_radio_response(Hass(), SimpleNamespace(text="모르는 채널"), ["korea_radio_hacs_1"], lambda: [], {}, question)
            self.assertEqual(question.failures, 1)
            result = await radio.async_radio_response(Hass(), SimpleNamespace(text="모르는 채널"), ["korea_radio_hacs_1"], lambda: [], {}, question)
            self.assertIn("마쳤어요", result)
            call.assert_not_awaited()

    async def test_new_command_and_unknown_speaker_do_not_play(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        providers = ["korea_radio_hacs_1"]
        call = AsyncMock()
        with patch.object(radio, "corrected_local_targets", return_value=[]), patch.object(radio, "async_call_local_tool", call):
            question = await radio.async_radio_response(Hass(), SimpleNamespace(text="라디오 켜줘"), providers, lambda: [], {})
            unrelated = await radio.async_radio_response(Hass(), SimpleNamespace(text="거실 불 꺼줘"), providers, lambda: [], {}, question)
            self.assertIsNone(unrelated)
            question = await radio.async_radio_response(Hass(), SimpleNamespace(text="쿨 에프엠"), providers, lambda: [], {}, question)
            question = await radio.async_radio_response(Hass(), SimpleNamespace(text="없는 스피커"), providers, lambda: [], {}, question)
            self.assertEqual(question.failures, 1)
            call.assert_not_awaited()

    async def test_unrecognized_radio_playback_does_not_fall_through(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        providers = ["korea_radio_hacs_1"]
        call = AsyncMock()
        with patch.object(radio, "async_call_local_tool", call):
            result = await radio.async_radio_response(Hass(), SimpleNamespace(text="거실에서 모르는 라디오 틀어줘"), providers, lambda: [], {})
            self.assertIsInstance(result, radio.RadioQuestion)
            self.assertEqual(result.field, "channel")
            stop = await radio.async_radio_response(Hass(), SimpleNamespace(text="라디오 꺼줘"), providers, lambda: [], {})
            self.assertEqual(stop.field, "stop_target")
            call.assert_not_awaited()

    async def test_unknown_channel_keeps_valid_area(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        area = SimpleNamespace(kind="area", identity="living", labels=("거실",), domains=frozenset(), area_id="living")
        player = SimpleNamespace(kind="name", identity="media_player.living", labels=("거실 스피커",), domains=frozenset({"media_player"}), area_id="living")
        call = AsyncMock(return_value=SimpleNamespace(error=False))
        with patch.object(radio, "async_call_local_tool", call):
            question = await radio.async_radio_response(Hass(), SimpleNamespace(text="거실에 모르는 라디오 틀어줘"), ["korea_radio_hacs_1"], lambda: [area, player], {})
            self.assertEqual(question.target, "거실")
            speech = await radio.async_radio_response(Hass(), SimpleNamespace(text="쿨 에프엠"), ["korea_radio_hacs_1"], lambda: [area, player], {}, question)
            self.assertIn("재생을 요청했어요", speech)
            self.assertEqual(call.await_args.args[4]["entity_id"], player.identity)

    # Area requests must never select a player from a different area.
    # Related files: radio.py, conversation.py.
    async def test_area_player_selection_and_ambiguity(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        def item(kind, identity, labels, area_id=None, domains=()):
            return SimpleNamespace(kind=kind, identity=identity, labels=labels, area_id=area_id, domains=frozenset(domains))

        area = item("area", "living", ("거실",))
        player = item("name", "media_player.living", ("소파 스피커",), "living", ("media_player",))
        second = item("name", "media_player.second", ("텔레비전",), "living", ("media_player",))
        outsider = item("name", "media_player.other", ("서재 스피커",), "study", ("media_player",))
        call = AsyncMock(return_value=SimpleNamespace(error=False))
        providers = ["korea_radio_hacs_1"]
        request = SimpleNamespace(text="거실에 케이비에스 쿨 에프엠 틀어 줘")
        with patch.object(radio, "async_call_local_tool", call):
            speech = await radio.async_radio_response(Hass(), request, providers, lambda: [area, player, outsider], {})
            self.assertIn("재생을 요청했어요", speech)
            self.assertEqual(call.await_args.args[4]["entity_id"], player.identity)
            call.reset_mock()
            question = await radio.async_radio_response(Hass(), request, providers, lambda: [area, player, second, outsider], {})
            self.assertEqual(set(question.candidates), {player.identity, second.identity})
            reply = await radio.async_radio_response(Hass(), SimpleNamespace(text="서재 스피커"), providers, lambda: [area, player, second, outsider], {}, question)
            self.assertEqual(reply.failures, 1)
            call.assert_not_awaited()
            speech = await radio.async_radio_response(Hass(), SimpleNamespace(text="소파 스피커"), providers, lambda: [area, player, second, outsider], {}, question)
            self.assertIn("재생을 요청했어요", speech)
            self.assertEqual(call.await_args.args[4]["entity_id"], player.identity)
            call.reset_mock()
            missing = await radio.async_radio_response(Hass(), request, providers, lambda: [area, outsider], {})
            self.assertIn("찾지 못했어요", missing)
            call.assert_not_awaited()

    # Correct an area only when it resolves uniquely to an exposed player.
    # Related files: radio.py, local_tools.py.
    async def test_misheard_area_obeys_correction_settings(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        area = SimpleNamespace(kind="area", identity="study", labels=("서재",), area_id=None, domains=frozenset())
        player = SimpleNamespace(kind="name", identity="media_player.study", labels=("스피커",), area_id="study", domains=frozenset({"media_player"}))
        request = SimpleNamespace(text="서제에 케이비에스 쿨 에프엠 틀어 줘")
        call = AsyncMock(return_value=SimpleNamespace(error=False))
        with patch.object(radio, "async_call_local_tool", call):
            await radio.async_radio_response(Hass(), request, ["korea_radio_hacs_1"], lambda: [area, player], {"correction_enabled": True})
            self.assertEqual(call.await_args.args[4]["entity_id"], player.identity)
            call.reset_mock()
            await radio.async_radio_response(Hass(), request, ["korea_radio_hacs_1"], lambda: [area, player], {"correction_enabled": True, "area_correction": False, "name_correction": False})
            call.assert_not_awaited()

    # Keep an explicit device name when area correction is enabled.
    # Related files: radio.py, local_tools.py.
    async def test_explicit_missing_device_does_not_select_area_player(self):
        class Hass:
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        area = SimpleNamespace(kind="area", identity="room", labels=("작은방",), area_id=None, domains=frozenset())
        player = SimpleNamespace(kind="name", identity="media_player.speaker", labels=("스피커",), area_id="room", domains=frozenset({"media_player"}))
        call = AsyncMock(return_value=SimpleNamespace(error=False))
        options = {"correction_enabled": True, "name_correction": False}
        with patch.object(radio, "async_call_local_tool", call):
            for name in ("작은방 TV", "작은방TV", "작은방 2"):
                with self.subTest(name=name):
                    await radio.async_radio_response(Hass(), SimpleNamespace(text=f"{name}에서 89.1 틀어줘"), ["korea_radio_hacs_1"], lambda: [area, player], options)
                    call.assert_not_awaited()
            await radio.async_radio_response(Hass(), SimpleNamespace(text="작은방에서 89.1 틀어줘"), ["korea_radio_hacs_1"], lambda: [area, player], options)
            self.assertEqual(call.await_args.args[4]["entity_id"], player.identity)

    # Stop only one exposed player in the specified or caller's area.
    # Related files: radio.py, KoreanAssistRadio.yaml.
    async def test_stop_radio_area_caller_and_followup(self):
        class Hass:
            services = SimpleNamespace(async_call=AsyncMock())
            async def async_add_executor_job(self, function, *args):
                return function(*args)

        hass = Hass()
        areas = [SimpleNamespace(kind="area", identity="study", labels=("서재",), domains=frozenset(), area_id="study"),
                 SimpleNamespace(kind="area", identity="living", labels=("거실",), domains=frozenset(), area_id="living")]
        players = [SimpleNamespace(kind="name", identity="media_player.study", labels=("서재 스피커",), domains=frozenset({"media_player"}), area_id="study"),
                   SimpleNamespace(kind="name", identity="media_player.living", labels=("거실 스피커",), domains=frozenset({"media_player"}), area_id="living")]
        device = SimpleNamespace()
        registry = SimpleNamespace(async_get=lambda device_id: device)
        providers = ["korea_radio_hacs_1"]
        with patch.object(radio.device_registry, "async_get", return_value=registry, create=True), patch.object(radio.device_registry, "async_get_effective_area_id", return_value="study", create=True):
            for text in ("라디오 꺼줘", "라디오 멈춰줘", "라디오 정지해줘", "라디오 중지해 주세요"):
                with self.subTest(text=text):
                    await radio.async_radio_response(hass, SimpleNamespace(text=text, device_id="caller", context=None), providers, lambda: areas + players, {})
                    self.assertEqual(hass.services.async_call.await_args.args[2]["entity_id"], players[0].identity)
            await radio.async_radio_response(hass, SimpleNamespace(text="거실에서 라디오 꺼줘", device_id="caller", context=None), providers, lambda: areas + players, {})
            self.assertEqual(hass.services.async_call.await_args.args[2]["entity_id"], players[1].identity)
            hass.services.async_call.reset_mock()
            question = await radio.async_radio_response(hass, SimpleNamespace(text="라디오 꺼줘", device_id=None, context=None), providers, lambda: areas + players, {})
            self.assertEqual(question.field, "stop_target")
            hass.services.async_call.assert_not_awaited()
            await radio.async_radio_response(hass, SimpleNamespace(text="서재 스피커", context=None), providers, lambda: areas + players, {}, question)
            self.assertEqual(hass.services.async_call.await_args.args[2]["entity_id"], players[0].identity)
            second = SimpleNamespace(kind="name", identity="media_player.second", labels=("다른 스피커",), domains=frozenset({"media_player"}), area_id="study")
            hass.services.async_call.reset_mock()
            question = await radio.async_radio_response(hass, SimpleNamespace(text="라디오 꺼줘", device_id="caller", context=None), providers, lambda: areas + players + [second], {})
            self.assertEqual(set(question.candidates), {players[0].identity, second.identity})
            hass.services.async_call.assert_not_awaited()
            retry = await radio.async_radio_response(hass, SimpleNamespace(text="거실 스피커", context=None), providers, lambda: areas + players + [second], {}, question)
            self.assertEqual(retry.failures, 1)
            hass.services.async_call.assert_not_awaited()
            await radio.async_radio_response(hass, SimpleNamespace(text="다른 스피커", context=None), providers, lambda: areas + players + [second], {}, question)
            self.assertEqual(hass.services.async_call.await_args.args[2]["entity_id"], second.identity)
