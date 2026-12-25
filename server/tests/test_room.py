"""ルーム状態機械のテスト。

とくに早押し判定は、複数端末での同時押しを手動で再現できないため
ここが唯一現実的な検証手段になる。
"""

from __future__ import annotations

import pytest

from app.protocol import AiAnswerView, AiModelAnswerView
from app.quiz import Question
from app.room import Room


def make_question(seq: int) -> Question:
    return Question(
        id=f"20260820/{seq}",
        batch="20260820",
        seq=seq,
        wav=f"20260820/{seq}.wav",
        txt=f"20260820/{seq}.txt",
        lab=f"20260820/{seq}.lab",
        text=f"問題{seq}",
        answers=[f"答え{seq}"],
    )


@pytest.fixture
def room() -> Room:
    return Room(questions=[make_question(0), make_question(1)])


@pytest.fixture
def started_room(room: Room) -> Room:
    """2 人が参加し、出題が始まった状態。"""
    room.join("たけ", None)
    room.join("はな", None)
    room.start_question()
    return room


class TestJoin:
    def test_参加すると一覧に載る(self, room: Room) -> None:
        player = room.join("たけ", None)

        assert player.name == "たけ"
        assert player.connected is True
        assert room.players[player.id] is player

    def test_token_で同じ参加者として復帰する(self, room: Room) -> None:
        """リロードで別人になってしまうのを防ぐ。"""
        first = room.join("たけ", None)
        again = room.join("たけ", first.token)

        assert again.id == first.id
        assert len(room.players) == 1

    def test_未知の_token_なら新規参加になる(self, room: Room) -> None:
        first = room.join("たけ", None)
        other = room.join("はな", "でたらめなトークン")

        assert other.id != first.id
        assert len(room.players) == 2

    def test_再接続で名前を更新できる(self, room: Room) -> None:
        first = room.join("たけ", None)
        again = room.join("たけし", first.token)

        assert again.id == first.id
        assert again.name == "たけし"

    def test_長い名前は切り詰める(self, room: Room) -> None:
        """投影画面のレイアウトが崩れないようにする。"""
        player = room.join("あ" * 30, None)

        assert len(player.name) == 12

    def test_空の名前は名無しになる(self, room: Room) -> None:
        assert room.join("   ", None).name == "名無し"

    def test_切断しても一覧から消えない(self, room: Room) -> None:
        """投影画面から名前が消えると出題者が混乱するため。"""
        player = room.join("たけ", None)
        room.disconnect(player.id)

        assert player.id in room.players
        assert room.players[player.id].connected is False

    def test_同名が複数居ると連番が付く(self, room: Room) -> None:
        first = room.join("たけ", None)
        second = room.join("たけ", None)
        names = room.display_names()

        assert names[first.id] == "たけ (1)"
        assert names[second.id] == "たけ (2)"

    def test_同名が居なければ連番は付かない(self, room: Room) -> None:
        player = room.join("たけ", None)

        assert room.display_names()[player.id] == "たけ"


class TestStartQuestion:
    def test_出題すると_reading_になる(self, room: Room) -> None:
        room.start_question()

        assert room.phase == "reading"
        assert room.question is not None

    def test_出題のたびに_round_id_が増える(self, room: Room) -> None:
        room.start_question()
        first = room.round_id
        room.next_question()
        room.start_question()

        assert room.round_id == first + 1

    def test_問題を指定して出題できる(self, room: Room) -> None:
        question = room.start_question("20260820/1")

        assert question is not None
        assert question.id == "20260820/1"

    def test_存在しない問題を指定すると_none(self, room: Room) -> None:
        assert room.start_question("存在しない") is None

    def test_直前と同じ問題は連続しない(self, room: Room) -> None:
        first = room.start_question()
        assert first is not None

        for _ in range(20):
            room.next_question()
            following = room.start_question()
            assert following is not None
            assert following.id != first.id
            first = following

    def test_一巡するまで再出題されない(self) -> None:
        room = Room(questions=[make_question(seq) for seq in range(5)])

        drawn = []
        for _ in range(5):
            question = room.start_question()
            assert question is not None
            drawn.append(question.id)
            room.next_question()

        assert len(set(drawn)) == 5

    def test_誤答で終わった問題も再出題されない(self) -> None:
        """会場で読み上げられた時点で消費されている。山へは戻さない。"""
        room = Room(questions=[make_question(seq) for seq in range(5)])
        room.join("たけ", None)
        player_id = next(iter(room.players))

        drawn = []
        for _ in range(5):
            question = room.start_question()
            assert question is not None
            drawn.append(question.id)

            room.buzz(player_id, room.round_id)
            room.check(room.round_id)
            room.judge(room.round_id, correct=False)
            room.next_question()

        assert len(set(drawn)) == 5

    def test_スルーで終わった問題も再出題されない(self) -> None:
        room = Room(questions=[make_question(seq) for seq in range(5)])

        drawn = []
        for _ in range(5):
            question = room.start_question()
            assert question is not None
            drawn.append(question.id)

            room.reading_ended(room.round_id)
            room.time_up(room.round_id)
            room.judge(room.round_id, correct=False)
            room.next_question()

        assert len(set(drawn)) == 5

    def test_指定して出した問題は同じ一巡で再出題されない(self) -> None:
        room = Room(questions=[make_question(seq) for seq in range(5)])

        room.start_question("20260820/3")
        room.next_question()

        rest = []
        for _ in range(4):
            question = room.start_question()
            assert question is not None
            rest.append(question.id)
            room.next_question()

        assert "20260820/3" not in rest


class TestBuzz:
    def test_最初の一人だけが通る(self, started_room: Room) -> None:
        """完了条件: 先着 1 件だけが accepted、後続は too_late。"""
        first_id, second_id = list(started_room.players)

        first = started_room.buzz(first_id, started_room.round_id)
        second = started_room.buzz(second_id, started_room.round_id)

        assert first.accepted is True
        assert first.player is not None
        assert first.player.id == first_id

        assert second.accepted is False
        assert second.reason == "too_late"

    def test_同一人物の連打も二度目は弾く(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))

        assert started_room.buzz(player_id, started_room.round_id).accepted is True
        assert started_room.buzz(player_id, started_room.round_id).reason == "too_late"

    def test_古いラウンドの_buzz_は弾く(self, started_room: Room) -> None:
        """完了条件: round_id 不一致は stale_round。

        前問の押し込みが遅延して次問に届くのを防ぐ。
        """
        player_id = next(iter(started_room.players))
        stale = started_room.round_id - 1

        result = started_room.buzz(player_id, stale)

        assert result.accepted is False
        assert result.reason == "stale_round"
        assert started_room.phase == "reading"

    def test_新しすぎるラウンドの_buzz_も弾く(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))

        result = started_room.buzz(player_id, started_room.round_id + 1)

        assert result.reason == "stale_round"

    @pytest.mark.parametrize("phase", ["idle", "timeUp", "result"])
    def test_reading_以外では受け付けない(self, started_room: Room, phase: str) -> None:
        """完了条件: reading 以外での buzz は wrong_phase。

        buzzed は「先客が居る」状態なので too_late が正しく、別途検証する。
        """
        player_id = next(iter(started_room.players))
        started_room.phase = phase  # type: ignore[assignment]

        result = started_room.buzz(player_id, started_room.round_id)

        assert result.accepted is False
        assert result.reason == "wrong_phase"

    def test_idle_では受け付けない(self, room: Room) -> None:
        player = room.join("たけ", None)

        result = room.buzz(player.id, room.round_id)

        assert result.reason == "wrong_phase"

    def test_お手つき中の回答者は弾く(self, started_room: Room) -> None:
        """完了条件: locked_out の回答者は locked_out。

        判定で locked_out になった後、同じラウンドで再度出題し直しても弾かれる。
        """
        first_id, second_id = list(started_room.players)
        round_id = started_room.round_id

        started_room.buzz(first_id, round_id)
        started_room.check(round_id)
        started_room.judge(round_id, correct=False)

        # 判定後は result なので、押せる phase へ戻して確認する
        started_room.phase = "reading"
        started_room.buzzed = None

        rejected = started_room.buzz(first_id, round_id)
        accepted = started_room.buzz(second_id, round_id)

        assert rejected.accepted is False
        assert rejected.reason == "locked_out"
        assert accepted.accepted is True

    def test_未参加の_id_は弾く(self, started_room: Room) -> None:
        result = started_room.buzz("p_999", started_room.round_id)

        assert result.accepted is False

    def test_buzz_すると_phase_が変わる(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)

        assert started_room.phase == "buzzed"
        assert started_room.buzzed is not None
        assert started_room.buzzed.id == player_id


class TestReadingEnded:
    def test_読み切ると_readingended_になる(self, started_room: Room) -> None:
        """読み切っただけでは締め切らない。まだ押せる。"""
        assert started_room.reading_ended(started_room.round_id) is True
        assert started_room.phase == "readingEnded"

    def test_読み切った後も早押しできる(self, started_room: Room) -> None:
        """読み切ってから数秒は押させるのが通例のため。"""
        player_id = next(iter(started_room.players))
        started_room.reading_ended(started_room.round_id)

        result = started_room.buzz(player_id, started_room.round_id)

        assert result.accepted is True
        assert started_room.phase == "buzzed"

    def test_古いラウンドなら無視する(self, started_room: Room) -> None:
        assert started_room.reading_ended(started_room.round_id - 1) is False
        assert started_room.phase == "reading"

    def test_押された後は_phase_を変えずフラグだけ立てる(self, started_room: Room) -> None:
        """buzz と読み切りが競合しても、先に成立した buzz を優先する。"""
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)

        assert started_room.reading_ended(started_room.round_id) is True
        assert started_room.phase == "buzzed"
        assert started_room.reading_done is True


class TestTimeUp:
    def test_締め切ると_timeup_になる(self, started_room: Room) -> None:
        started_room.reading_ended(started_room.round_id)

        assert started_room.time_up(started_room.round_id) is True
        assert started_room.phase == "timeUp"

    def test_締め切ると押せなくなる(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.reading_ended(started_room.round_id)
        started_room.time_up(started_room.round_id)

        assert started_room.buzz(player_id, started_room.round_id).reason == "wrong_phase"

    def test_読み切る前は締め切れない(self, started_room: Room) -> None:
        assert started_room.time_up(started_room.round_id) is False
        assert started_room.phase == "reading"

    def test_古いラウンドなら無視する(self, started_room: Room) -> None:
        started_room.reading_ended(started_room.round_id)

        assert started_room.time_up(started_room.round_id - 1) is False


class TestCheck:
    def test_buzzed_から_check_へ進める(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)

        assert started_room.check(started_room.round_id) is True
        assert started_room.phase == "check"

    def test_押されていなければ_check_できない(self, started_room: Room) -> None:
        assert started_room.check(started_room.round_id) is False

    def test_古いラウンドなら無視する(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)

        assert started_room.check(started_room.round_id - 1) is False


class TestJudge:
    def test_正解で_result_になる(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)
        started_room.check(started_room.round_id)

        assert started_room.judge(started_room.round_id, correct=True) is True
        assert started_room.phase == "result"
        assert started_room.judgement is not None
        assert started_room.judgement.correct is True
        assert started_room.judgement.player_id == player_id

    def test_誤答するとお手つきになる(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)
        started_room.check(started_room.round_id)
        started_room.judge(started_room.round_id, correct=False)

        assert started_room.players[player_id].locked_out is True

    def test_正解ならお手つきにしない(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)
        started_room.check(started_room.round_id)
        started_room.judge(started_room.round_id, correct=True)

        assert started_room.players[player_id].locked_out is False

    def test_締め切り後は回答者なしで判定できる(self, started_room: Room) -> None:
        """誰も押さずに締め切った場合。判定対象の回答者が居ない。"""
        started_room.reading_ended(started_room.round_id)
        started_room.time_up(started_room.round_id)

        assert started_room.judge(started_room.round_id, correct=False) is True
        assert started_room.phase == "result"
        assert started_room.judgement is None

    @pytest.mark.parametrize("phase", ["reading", "readingEnded"])
    def test_check_の前は判定できない(self, started_room: Room, phase: str) -> None:
        """正解を確認する前に判定させない。"""
        started_room.phase = phase  # type: ignore[assignment]

        assert started_room.judge(started_room.round_id, correct=True) is False

    def test_古いラウンドなら無視する(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)
        started_room.check(started_room.round_id)

        assert started_room.judge(started_room.round_id - 1, correct=True) is False


class TestRelease:
    def test_解除すると同じ問題へ戻る(self, started_room: Room) -> None:
        question = started_room.question
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)

        assert started_room.release(started_room.round_id) is True
        assert started_room.phase == "reading"
        assert started_room.question is question
        assert started_room.buzzed is None
        assert started_room.judgement is None

    def test_解除ではお手つきにしない(self, started_room: Room) -> None:
        """押し間違いの取り消しなので、判定を経ていない人を罰しない。"""
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)
        started_room.release(started_room.round_id)

        assert started_room.players[player_id].locked_out is False

    def test_解除した本人がまた押せる(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)
        started_room.release(started_room.round_id)

        assert started_room.buzz(player_id, started_room.round_id).accepted is True

    @pytest.mark.parametrize("phase", ["reading", "readingEnded", "check", "timeUp", "result"])
    def test_buzzed_以外からは解除できない(self, started_room: Room, phase: str) -> None:
        started_room.phase = phase  # type: ignore[assignment]

        assert started_room.release(started_room.round_id) is False

    def test_古いラウンドなら無視する(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)

        assert started_room.release(started_room.round_id - 1) is False


class TestNextQuestion:
    def test_idle_へ戻る(self, started_room: Room) -> None:
        started_room.next_question()

        assert started_room.phase == "idle"
        assert started_room.question is None
        assert started_room.buzzed is None

    def test_お手つきが解除される(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)
        started_room.check(started_room.round_id)
        started_room.judge(started_room.round_id, correct=False)
        started_room.next_question()

        assert started_room.players[player_id].locked_out is False

    def test_出題し直してもお手つきは解除される(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)
        started_room.check(started_room.round_id)
        started_room.judge(started_room.round_id, correct=False)
        started_room.start_question()

        assert started_room.players[player_id].locked_out is False


class TestStateMessage:
    def test_出題者には問題文を送る(self, started_room: Room) -> None:
        message = started_room.to_state_message(for_host=True)

        assert message.question is not None
        assert message.question.text.startswith("問題")

    @pytest.mark.parametrize("phase", ["reading", "readingEnded", "buzzed"])
    def test_判定前は出題者にも正解を送らない(self, started_room: Room, phase: str) -> None:
        """投影は参加者も見るので、正解が出ていると読んで答えられてしまう。

        表示するかどうかをフロントに委ねず、送らないことで担保する。
        """
        started_room.phase = phase  # type: ignore[assignment]

        message = started_room.to_state_message(for_host=True)

        assert message.question is not None
        assert message.question.answers is None

    @pytest.mark.parametrize("phase", ["check", "timeUp", "result"])
    def test_正解を確認する段になったら送る(self, started_room: Room, phase: str) -> None:
        started_room.phase = phase  # type: ignore[assignment]

        message = started_room.to_state_message(for_host=True)

        assert started_room.question is not None
        assert message.question is not None
        assert message.question.answers == started_room.question.answers

    def test_回答者には_check_でも正解を送らない(self, started_room: Room) -> None:
        started_room.phase = "check"

        message = started_room.to_state_message(for_host=False)

        assert message.question is None

    def test_回答者には問題を送らない(self, started_room: Room) -> None:
        """音声より先に問題文が読めると早押しの意味が無くなる。"""
        message = started_room.to_state_message(for_host=False)

        assert message.question is None

    def test_参加者一覧が含まれる(self, started_room: Room) -> None:
        message = started_room.to_state_message(for_host=False)

        assert {player.name for player in message.players} == {"たけ", "はな"}

    def test_buzz_した人が含まれる(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.buzz(player_id, started_room.round_id)

        message = started_room.to_state_message(for_host=False)

        assert message.buzzed is not None
        assert message.buzzed.player_id == player_id

    def test_同名の連番が反映される(self, room: Room) -> None:
        room.join("たけ", None)
        room.join("たけ", None)

        message = room.to_state_message(for_host=False)

        assert {player.name for player in message.players} == {"たけ (1)", "たけ (2)"}

    def test_残数と全問数が載る(self, room: Room) -> None:
        message = room.to_state_message(for_host=True)

        assert message.total_questions == 2
        assert message.remaining_questions == 2

    def test_出題すると残数が減る(self, room: Room) -> None:
        room.start_question()

        message = room.to_state_message(for_host=True)

        assert message.remaining_questions == 1
        assert message.total_questions == 2

    def test_一巡すると残数が戻る(self, room: Room) -> None:
        for _ in range(2):
            room.start_question()
            room.next_question()
        assert room.to_state_message(for_host=True).remaining_questions == 0

        room.start_question()

        # 組み直した 2 問から 1 問取った状態
        assert room.to_state_message(for_host=True).remaining_questions == 1


def _buzz(room: Room, player_id: str) -> None:
    assert room.buzz(player_id, room.round_id).accepted


class TestJudgeFromBuzzed:
    """チェックを経ずに buzzed から判定する。不正解なら問題を続ける。"""

    def test_正解なら_result(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        _buzz(started_room, player_id)

        assert started_room.judge(started_room.round_id, correct=True) is True
        assert started_room.phase == "result"
        assert started_room.judgement is not None and started_room.judgement.correct

    def test_不正解なら押した人をお手つきにして_reading_へ戻る(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        _buzz(started_room, player_id)

        assert started_room.judge(started_room.round_id, correct=False) is True
        assert started_room.phase == "reading"
        assert started_room.buzzed is None
        assert started_room.judgement is None
        assert started_room.players[player_id].locked_out is True

    def test_読み切った後の不正解は_readingended_へ戻る(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.reading_ended(started_room.round_id)
        _buzz(started_room, player_id)

        started_room.judge(started_room.round_id, correct=False)

        assert started_room.phase == "readingEnded"

    def test_buzzed_の間に読み切りが届いても継続後は_readingended(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        _buzz(started_room, player_id)
        started_room.reading_ended(started_room.round_id)

        started_room.judge(started_room.round_id, correct=False)

        assert started_room.phase == "readingEnded"

    def test_継続後は別の参加者が押せて_押した本人は押せない(self, started_room: Room) -> None:
        first = next(iter(started_room.players))
        second = started_room.join("次郎", None).id
        _buzz(started_room, first)
        started_room.judge(started_room.round_id, correct=False)
        started_room.continue_reading(started_room.round_id)

        assert started_room.buzz(first, started_room.round_id).reason == "locked_out"
        assert started_room.buzz(second, started_room.round_id).accepted is True

    def test_check_からの不正解は従来どおり_result(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        _buzz(started_room, player_id)
        started_room.check(started_room.round_id)

        started_room.judge(started_room.round_id, correct=False)

        assert started_room.phase == "result"
        assert started_room.judgement is not None and not started_room.judgement.correct

    def test_readingended_で押されて_release_しても_readingended(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        started_room.reading_ended(started_room.round_id)
        _buzz(started_room, player_id)

        started_room.release(started_room.round_id)

        assert started_room.phase == "readingEnded"

    def test_start_question_で_reading_done_は下りる(self, started_room: Room) -> None:
        started_room.reading_ended(started_room.round_id)
        started_room.phase = "result"
        started_room.next_question()
        started_room.start_question()

        assert started_room.reading_done is False


class TestAwaitingResume:
    """不正解で継続した後は、司会者の「再開」まで読み上げも早押しも待つ。"""

    def _wrong(self, room: Room) -> str:
        player_id = next(iter(room.players))
        _buzz(room, player_id)
        room.judge(room.round_id, correct=False)
        return player_id

    def test_不正解の継続で待ち状態になり_状態通知に載る(self, started_room: Room) -> None:
        self._wrong(started_room)

        assert started_room.phase == "reading" and started_room.awaiting_resume is True
        assert started_room.to_state_message(for_host=True).awaiting_resume is True
        assert started_room.to_state_message(for_host=False).awaiting_resume is True

    def test_待っている間は早押しを受け付けない(self, started_room: Room) -> None:
        second = started_room.join("次郎", None).id
        self._wrong(started_room)

        result = started_room.buzz(second, started_room.round_id)

        assert result.accepted is False and result.reason == "wrong_phase"

    def test_読み切り後の継続でも待つ(self, started_room: Room) -> None:
        second = started_room.join("次郎", None).id
        started_room.reading_ended(started_room.round_id)
        self._wrong(started_room)

        assert started_room.phase == "readingEnded" and started_room.awaiting_resume is True
        assert started_room.buzz(second, started_room.round_id).reason == "wrong_phase"

    def test_再開すると押せる_戻り先は変わらない(self, started_room: Room) -> None:
        second = started_room.join("次郎", None).id
        started_room.reading_ended(started_room.round_id)
        self._wrong(started_room)

        assert started_room.continue_reading(started_room.round_id) is True

        assert started_room.awaiting_resume is False and started_room.phase == "readingEnded"
        assert started_room.buzz(second, started_room.round_id).accepted is True

    def test_待っていないとき_ラウンドが違うときの再開は拒否する(self, started_room: Room) -> None:
        assert started_room.continue_reading(started_room.round_id) is False
        self._wrong(started_room)
        assert started_room.continue_reading(started_room.round_id + 1) is False
        assert started_room.awaiting_resume is True

    def test_release_は待たない(self, started_room: Room) -> None:
        second = started_room.join("次郎", None).id
        player_id = next(iter(started_room.players))
        _buzz(started_room, player_id)

        started_room.release(started_room.round_id)

        assert started_room.awaiting_resume is False
        assert started_room.buzz(second, started_room.round_id).accepted is True

    def test_check_を経た不正解は待たない(self, started_room: Room) -> None:
        player_id = next(iter(started_room.players))
        _buzz(started_room, player_id)
        started_room.check(started_room.round_id)
        started_room.judge(started_room.round_id, correct=False)

        assert started_room.phase == "result" and started_room.awaiting_resume is False

    def test_タイムアップと次の出題と_next_で下りる(self, started_room: Room) -> None:
        started_room.reading_ended(started_room.round_id)
        self._wrong(started_room)
        started_room.time_up(started_room.round_id)
        assert started_room.awaiting_resume is False

        started_room.phase = "result"
        started_room.next_question()
        started_room.start_question()
        self._wrong(started_room)
        started_room.start_question()
        assert started_room.awaiting_resume is False
        self._wrong(started_room)
        started_room.phase = "result"
        started_room.next_question()
        assert started_room.awaiting_resume is False


class TestAiPressed:
    """AI は一度押したラウンドで押し直さない。人間の不正解・解除の後は判定を再開できる。"""

    def test_人間の不正解の後_再開すれば_ai_も押せる(self, started_room: Room) -> None:
        human = next(iter(started_room.players))
        ai = started_room.join_ai("AI")
        _buzz(started_room, human)
        started_room.judge(started_room.round_id, correct=False)
        assert started_room.buzz(ai.id, started_room.round_id).reason == "wrong_phase"

        started_room.continue_reading(started_room.round_id)

        assert started_room.buzz(ai.id, started_room.round_id).accepted is True

    def test_人間の_release_の後も_ai_は押せる(self, started_room: Room) -> None:
        human = next(iter(started_room.players))
        ai = started_room.join_ai("AI")
        _buzz(started_room, human)
        started_room.release(started_room.round_id)

        assert started_room.buzz(ai.id, started_room.round_id).accepted is True

    def test_ai_が押して不正解なら押し直せない(self, started_room: Room) -> None:
        ai = started_room.join_ai("AI")
        _buzz(started_room, ai.id)
        started_room.judge(started_room.round_id, correct=False)
        started_room.continue_reading(started_room.round_id)

        assert started_room.ai_pressed is True
        assert started_room.buzz(ai.id, started_room.round_id).accepted is False

    def test_ai_を_release_しても押し直せない(self, started_room: Room) -> None:
        ai = started_room.join_ai("AI")
        _buzz(started_room, ai.id)
        started_room.release(started_room.round_id)

        assert started_room.ai_buzzed is False and started_room.ai_pressed is True
        result = started_room.buzz(ai.id, started_room.round_id)
        assert result.accepted is False and result.reason == "locked_out"

    def test_人間が押しただけでは_ai_pressed_は立たない(self, started_room: Room) -> None:
        human = next(iter(started_room.players))
        _buzz(started_room, human)

        assert started_room.ai_pressed is False

    def test_次の出題で下りる(self, started_room: Room) -> None:
        ai = started_room.join_ai("AI")
        _buzz(started_room, ai.id)
        started_room.judge(started_room.round_id, correct=True)
        started_room.next_question()
        started_room.start_question()

        assert started_room.ai_pressed is False
        assert started_room.buzz(ai.id, started_room.round_id).accepted is True


def _ai_answer() -> AiAnswerView:
    return AiAnswerView(
        answer="富士山",
        reason="2/2",
        models=[AiModelAnswerView(label="Claude", answer="富士山", elapsed_ms=1)],
    )


class TestAiAnswerExposure:
    def test_ai_が押した_buzzed_では総合回答だけを投影へ出す(self, started_room: Room) -> None:
        ai = started_room.join_ai("AI")
        _buzz(started_room, ai.id)
        assert started_room.set_ai_answer(started_room.round_id, _ai_answer())

        shown = started_room.to_state_message(for_host=True).ai_answer
        assert shown is not None
        assert shown.answer == "富士山" and shown.models == [] and shown.reason == ""

    def test_スマホには押した時点から全体を出す(self, started_room: Room) -> None:
        ai = started_room.join_ai("AI")
        _buzz(started_room, ai.id)
        started_room.set_ai_answer(started_room.round_id, _ai_answer())

        shown = started_room.to_state_message(for_host=False, for_controller=True).ai_answer
        assert shown is not None and len(shown.models) == 1

    def test_回答者には送らない(self, started_room: Room) -> None:
        ai = started_room.join_ai("AI")
        _buzz(started_room, ai.id)
        started_room.set_ai_answer(started_room.round_id, _ai_answer())

        assert started_room.to_state_message(for_host=False).ai_answer is None

    def test_ai_の不正解で継続すると全体は_timeup_まで出ない(self, started_room: Room) -> None:
        human = started_room.join("次郎", None)
        ai = started_room.join_ai("AI")
        _buzz(started_room, ai.id)
        started_room.set_ai_answer(started_room.round_id, _ai_answer())
        started_room.judge(started_room.round_id, correct=False)
        started_room.continue_reading(started_room.round_id)

        assert started_room.ai_answer is not None
        assert started_room.to_state_message(for_host=True).ai_answer is None
        _buzz(started_room, human.id)
        assert started_room.to_state_message(for_host=True).ai_answer is None

        started_room.judge(started_room.round_id, correct=True)
        shown = started_room.to_state_message(for_host=True).ai_answer
        assert shown is not None and len(shown.models) == 1

    def test_継続後に届いた_ai_answer_も受理する(self, started_room: Room) -> None:
        ai = started_room.join_ai("AI")
        _buzz(started_room, ai.id)
        started_room.judge(started_room.round_id, correct=False)

        assert started_room.set_ai_answer(started_room.round_id, _ai_answer()) is True

    def test_人間の_release_では_ai_buzzed_は下りない(self, started_room: Room) -> None:
        human = started_room.join("次郎", None)
        ai = started_room.join_ai("AI")
        _buzz(started_room, ai.id)
        started_room.judge(started_room.round_id, correct=False)
        started_room.continue_reading(started_room.round_id)
        _buzz(started_room, human.id)
        started_room.release(started_room.round_id)

        assert started_room.ai_buzzed is True
        assert started_room.set_ai_answer(started_room.round_id, _ai_answer()) is True

    def test_ai_の回答権を_release_すると回答も消える(self, started_room: Room) -> None:
        ai = started_room.join_ai("AI")
        _buzz(started_room, ai.id)
        started_room.set_ai_answer(started_room.round_id, _ai_answer())
        started_room.release(started_room.round_id)

        assert started_room.ai_answer is None and started_room.ai_buzzed is False
        assert started_room.set_ai_answer(started_room.round_id, _ai_answer()) is False

    def test_next_で前問の_ai_回答はスマホにも載らない(self, started_room: Room) -> None:
        ai = started_room.join_ai("AI")
        _buzz(started_room, ai.id)
        started_room.set_ai_answer(started_room.round_id, _ai_answer())
        started_room.judge(started_room.round_id, correct=True)
        started_room.next_question()

        assert started_room.phase == "idle"
        assert started_room.to_state_message(for_host=False, for_controller=True).ai_answer is None
