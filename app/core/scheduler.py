import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from app.data import repo
from app.core.paths import asset_path, sound_file_path

LATE_SEC = 5   # 이보다 늦으면 울리지 않고 놓친 것으로 적는다
NO_SOUND_FILE = "종소리 파일이 없어 기본 종으로 울림"


def weekday_bit(dt):
    return 1 << dt.weekday()


def next_dt(base, hhmm):
    h, m = hhmm.split(":")
    return base.replace(hour=int(h), minute=int(m), second=0, microsecond=0)


@dataclass
class NextEvent:
    schedule_id: Optional[int]
    name: str
    run_at: datetime
    sound_name: str
    sound_file_name: str
    volume: float


def _volume_of(s):
    v = s["volume_override"] if s["volume_override"] is not None else s["sound_volume"]
    return float(v)


def _has_sound(path):
    try:
        return path.stat().st_size > 0
    except OSError:
        return False


class Scheduler:
    def __init__(self, conn, player):
        self.conn = conn
        self.player = player
        self.running = False
        self.paused = False           # 잠시 멈춤 (모든 기기가 함께, state.json 으로 맞춤)
        self.ring_enabled = True      # 이 기기에서 종 울리기 (기기마다 따로)
        self.next_event = None
        self.missed = []              # 마지막으로 놓친 종들 (on_event('missed') 때 볼 것)
        self._last_second = None
        self._last_now = None
        self._pause_cache = None      # (날짜, 오늘 쉼 여부)
        self._last_recompute = 0.0
        # UI 알림용 콜백: on_ring(event, forced), on_event(kind, event), on_log() — 기록을 남긴 뒤
        self.on_ring = None
        self.on_event = None
        self.on_log = None
        # 다른 기기의 기록: remote_logs(날짜) → [{occurred_at, schedule_id, result, device_name, ...}]
        self.remote_logs = None

    def start(self):
        self.running = True
        self.paused = repo.get_setting(self.conn, "paused", "0") == "1"
        self.ring_enabled = repo.get_setting(self.conn, "ring_device", "1") != "0"
        self.recompute_next()

    def invalidate(self):
        """시간표·설정이 바뀌면 캐시를 비운다."""
        self._pause_cache = None

    def is_paused_today(self, today=None):
        today = today or datetime.now().strftime("%Y-%m-%d")
        if self._pause_cache is None or self._pause_cache[0] != today:
            self._pause_cache = (today, repo.is_pause_today(self.conn, today))
        return self._pause_cache[1]

    def undo(self, schedule_id, date_str, action):
        """건너뛰기(SKIP_ONCE)나 미리 울림(FIRED_ONCE)을 취소한다."""
        n = repo.remove_override(self.conn, date_str, schedule_id, action)
        self.recompute_next()
        return n > 0

    def pause(self):
        self.set_paused(True)

    def resume(self):
        self.set_paused(False)

    def set_paused(self, on):
        self.paused = bool(on)
        repo.set_setting(self.conn, "paused", "1" if self.paused else "0")

    def set_ring_enabled(self, on):
        self.ring_enabled = bool(on)
        repo.set_setting(self.conn, "ring_device", "1" if self.ring_enabled else "0")

    def stop(self):
        self.running = False
        self.next_event = None

    @staticmethod
    def _date_of(ev):
        return ev.run_at.strftime("%Y-%m-%d")

    def skip_next_once(self):
        ev = self.next_event
        if not ev:
            return None
        repo.add_override(self.conn, self._date_of(ev), ev.schedule_id, "SKIP_ONCE", "admin")
        self.recompute_next()
        return ev

    def ring_next_now(self, ring=True):
        """다음 종을 지금 울린다. 이 기기에서 종을 울리지 않거나 ring 이 False 면 울린 것으로 표시만 한다
        (울리기 요청과 ring_at 에 울리기는 부르는 쪽에서)."""
        ev = self.next_event
        if not ev:
            return None
        if ring and self.ring_enabled:
            self._ring(ev, forced=True)
        repo.add_override(self.conn, self._date_of(ev), ev.schedule_id, "FIRED_ONCE", "forced")
        self.recompute_next()
        return ev

    def mark_schedule_fired(self, schedule_id, asked_at=None):
        """다른 기기의 울리기 요청: 그 일정의 다음 차례를 바로 울린 것으로 표시한다 (소리는 ring_event 로 ring_at 에).
        asked_at: 누른 때(이 기기 시각). 오늘 제시각 전에 눌렀는데 지나서 닿았으면 오늘 그 종을 가리킨 것이라,
        이미 울렸으면 None 을 돌려준다 (두 번 울리고 다음 차례가 빠지지 않게)."""
        rows = repo.get_schedules(self.conn, [schedule_id])
        if not rows:
            return None
        s = rows[0]
        now = datetime.now()
        today_at = next_dt(now, str(s["time_hhmm"]))
        if asked_at is not None and int(s["weekday_mask"]) & weekday_bit(now) and asked_at < today_at <= now:
            if repo.has_override(self.conn, today_at.strftime("%Y-%m-%d"), s["id"], "FIRED_ONCE"):
                self.recompute_next()
                return None
            run_at = today_at
        else:
            run_at = self._next_run_of(s, now)
        ev = NextEvent(int(s["id"]), str(s["name"]), run_at or now, str(s["sound_name"]), str(s["sound_file_name"]),
                       _volume_of(s))
        # 가리킨 종이 이미 미리 울림이면 울리기만 한다 (다음 수업일 종까지 빠지지 않게)
        if run_at is not None and not repo.has_override(self.conn, self._date_of(ev), ev.schedule_id, "FIRED_ONCE"):
            repo.add_override(self.conn, self._date_of(ev), ev.schedule_id, "FIRED_ONCE", "forced")
        self.recompute_next()
        return ev

    def ring_event(self, ev, detail="forced"):
        """울린 것으로 표시해 둔 종을 지금 울린다 (울리기 요청의 ring_at 에). 소리를 냈으면 True."""
        ok = self._ring(ev, forced=True, detail=detail)
        if not ok and ev.run_at > datetime.now():   # 못 울렸으니 제시각에 울리게 표시를 지운다
            try:
                self.undo(ev.schedule_id, self._date_of(ev), "FIRED_ONCE")
            except sqlite3.Error:
                self._rollback()
        return ok

    def ring_sound(self, sound, detail="forced"):
        """시간표 없이 직접 울린 종도 기록한다. 들어보기에서는 부르지 않는다."""
        ev = NextEvent(None, "", datetime.now(), str(sound["name"]), str(sound["file_name"]), float(sound["volume"]))
        self._ring(ev, forced=True, detail=detail, raise_on_error=True)

    def _next_run_of(self, s, now):
        """그 일정의 다음 차례. 이미 미리 울린 날도 그대로 돌려준다 (8일 안에 없으면 None)"""
        ov = repo.overrides_between(self.conn, now.strftime("%Y-%m-%d"),
                                    (now + timedelta(days=7)).strftime("%Y-%m-%d"))
        for day_offset in range(0, 8):
            base = (now + timedelta(days=day_offset)).replace(hour=0, minute=0, second=0, microsecond=0)
            if (int(s["weekday_mask"]) & weekday_bit(base)) == 0:
                continue
            run_at = next_dt(base, str(s["time_hhmm"]))
            if day_offset == 0 and run_at <= now:
                continue
            date_str = base.strftime("%Y-%m-%d")
            if "PAUSE_DAY" in ov.get((date_str, 0), ()):
                continue
            if "SKIP_ONCE" in ov.get((date_str, int(s["id"])), ()):
                continue
            return run_at
        return None

    def _rollback(self):
        try:
            self.conn.rollback()
        except sqlite3.Error:
            pass

    def _log(self, occurred_at, ev, result, detail):
        try:
            repo.insert_log(self.conn, occurred_at, ev.schedule_id, ev.name, ev.sound_name, result, detail)
        except sqlite3.Error:   # 디스크가 꽉 찼거나 파일이 잠김 → 기록만 빠지고 종은 계속 울린다
            self._rollback()
            return
        if self.on_log:
            try:
                self.on_log()
            except Exception:
                pass

    def _emit(self, kind, ev):
        if self.on_event:
            try:
                self.on_event(kind, ev)
            except Exception:
                pass

    def tick(self):
        if not self.running:
            return

        now = datetime.now()
        if self.paused:
            if self.next_event and now >= self.next_event.run_at:
                self.recompute_next()   # 멈춘 동안 지난 종을 다시 시작할 때 놓친 종으로 보지 않게
            return

        last, self._last_now = self._last_now, now
        if last is not None and now < last - timedelta(seconds=2):
            self.invalidate()   # 시계를 뒤로 맞춤 → 오늘 남은 종을 다시 잡는다
            self.recompute_next()
        second = now.replace(microsecond=0)
        if self._last_second == second:
            return
        self._last_second = second

        today = now.strftime("%Y-%m-%d")
        if self.is_paused_today(today):
            return

        if not self.next_event:
            # 예정된 종이 없으면 매초가 아니라 30초마다만 다시 계산
            if time.monotonic() - self._last_recompute >= 30:
                self.recompute_next()
            return

        if now < self.next_event.run_at:
            return

        ev = self.next_event
        self.next_event = None   # 아래에서 오류가 나도 같은 종을 매초 되풀이하지 않게 (다음 종은 recompute_next 가 잡는다)
        if not self.ring_enabled:
            # 이 기기에서는 울리지 않음: 소리도 기록도 없이 다음 종으로 넘어간다
            self.recompute_next()
            return

        late = int((now - ev.run_at).total_seconds())
        if late >= LATE_SEC:
            self.missed = [ev, *self._missed_after(ev, now)]
            for m in self.missed:
                self._log(now.strftime("%Y-%m-%d %H:%M:%S"), m, "MISSED", f"late={int((now - m.run_at).total_seconds())}s")
            self._emit("missed", ev)
            self.recompute_next(now - timedelta(seconds=LATE_SEC))
            if self.next_event is None or now < self.next_event.run_at:
                return
            ev, self.next_event = self.next_event, None   # 막 지난 종은 놓치지 않고 바로 울린다

        try:
            skip = repo.has_override(self.conn, self._date_of(ev), ev.schedule_id, "SKIP_ONCE")
        except sqlite3.Error:   # 확인할 수 없으면 울린다
            skip = False
        if skip:
            self._log(now.strftime("%Y-%m-%d %H:%M:%S"), ev, "SKIPPED", "")
            self._emit("skipped", ev)
            self.recompute_next()
            return

        self._ring(ev, forced=False)
        try:
            repo.add_override(self.conn, self._date_of(ev), ev.schedule_id, "FIRED_ONCE", "auto")
        except sqlite3.Error:
            self._rollback()
        self.recompute_next()

    def _missed_after(self, ev, now):
        """잠들었거나 멈춘 사이 ev 뒤로 함께 놓친 오늘 종."""
        acts = repo.overrides_for_date(self.conn, now.strftime("%Y-%m-%d"))
        out = []
        for s in repo.list_schedules(self.conn, repo.active_set_id(self.conn)):
            run_at = next_dt(now, str(s["time_hhmm"]))
            if int(s["enabled"]) != 1 or (int(s["weekday_mask"]) & weekday_bit(now)) == 0:
                continue
            if not ev.run_at < run_at <= now - timedelta(seconds=LATE_SEC):
                continue
            if {"SKIP_ONCE", "FIRED_ONCE"}.intersection(acts.get(int(s["id"]), ())):
                continue
            out.append(NextEvent(int(s["id"]), str(s["name"]), run_at, str(s["sound_name"]),
                                 str(s["sound_file_name"]), _volume_of(s)))
        return out

    def recompute_next(self, since=None):
        """다음 종을 다시 잡는다. since 를 주면 지금이 아니라 그때 뒤의 종부터 본다."""
        now = datetime.now()
        self._last_recompute = time.monotonic()
        try:
            repo.purge_stale_overrides(self.conn, now.strftime("%Y-%m-%d"))
        except sqlite3.Error:
            self._rollback()
        set_id = repo.active_set_id(self.conn)
        schedules = repo.list_schedules(self.conn, set_id)
        ov = repo.overrides_between(self.conn, now.strftime("%Y-%m-%d"),
                                    (now + timedelta(days=8)).strftime("%Y-%m-%d"))
        best = None

        for day_offset in range(0, 8):
            base = (now + timedelta(days=day_offset)).replace(hour=0, minute=0, second=0, microsecond=0)
            date_str = base.strftime("%Y-%m-%d")
            day_bit = weekday_bit(base)
            if "PAUSE_DAY" in ov.get((date_str, 0), ()):
                continue

            for s in schedules:
                if int(s["enabled"]) != 1:
                    continue
                if (int(s["weekday_mask"]) & day_bit) == 0:
                    continue

                run_at = next_dt(base, str(s["time_hhmm"]))
                if day_offset == 0 and run_at <= (since or now):
                    continue

                sid = int(s["id"])
                acts = ov.get((date_str, sid))
                if acts and ("SKIP_ONCE" in acts or "FIRED_ONCE" in acts):
                    continue

                ev = NextEvent(sid, str(s["name"]), run_at, str(s["sound_name"]),
                               str(s["sound_file_name"]), _volume_of(s))
                if best is None or ev.run_at < best.run_at:
                    best = ev

            if best is not None:
                break

        self.next_event = best
        self._warm_amplified(schedules)

    def _warm_amplified(self, schedules):
        """100%보다 크게 울릴 종소리는 미리 키워 둔다 (정시에 화면이 멈추지 않도록)."""
        warm = getattr(self.player, "prepare_async", None)
        if warm is None:
            return
        seen = set()
        for s in schedules:
            if int(s["enabled"]) != 1:
                continue
            vol = _volume_of(s)
            key = (str(s["sound_file_name"]), round(vol, 3))
            if vol > 1.0 and key not in seen:
                seen.add(key)
                try:
                    warm(str(sound_file_path(key[0])), vol)
                except Exception:
                    pass

    def today_events(self):
        """대시보드 타임라인용: 오늘 울릴(울린) 일정과 상태."""
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        base = now.replace(hour=0, minute=0, second=0, microsecond=0)
        bit = weekday_bit(now)
        set_id = repo.active_set_id(self.conn)
        results = self.today_results(today)
        overrides = repo.overrides_for_date(self.conn, today)
        paused_day = self.is_paused_today(today)
        nxt = self.next_event

        out = []
        for s in repo.list_schedules(self.conn, set_id):
            if int(s["enabled"]) != 1 or (int(s["weekday_mask"]) & bit) == 0:
                continue
            sid = int(s["id"])
            run_at = next_dt(base, str(s["time_hhmm"]))
            acts = overrides.get(sid, set())
            result, device = results.get(sid, (None, None))
            if run_at <= now:
                status = {"PLAYED": "played", "SKIPPED": "skipped", "FAILED": "failed",
                          "MISSED": "missed"}.get(result, "passed")
                if status == "passed" and "SKIP_ONCE" in acts:
                    status = "skipped"
            else:
                if "SKIP_ONCE" in acts:
                    status = "will_skip"
                elif "FIRED_ONCE" in acts:
                    status = "rang_early"   # 미리 울림 → 되돌리면 정해진 시간에 다시 울림
                elif paused_day:
                    status = "paused"
                elif nxt and nxt.schedule_id == sid and nxt.run_at == run_at:
                    status = "next"
                else:
                    status = "upcoming"
            out.append({
                "id": sid, "date": today, "time": str(s["time_hhmm"]), "run_at": run_at, "name": str(s["name"]),
                "sound": str(s["sound_name"]), "status": status,
                "device": device if run_at <= now else None,   # 다른 기기 기록이면 그 기기 이름
            })
        return out

    def _today_logs(self, today):
        """오늘 기록 (이 기기 + 다른 기기). device_name 이 None 이면 이 기기."""
        rows = [{"occurred_at": str(r["occurred_at"]), "schedule_id": r["schedule_id"],
                 "schedule_name": r["schedule_name"], "result": str(r["result"]), "device_name": None}
                for r in repo.logs_on(self.conn, today)]
        if self.remote_logs:
            try:
                rows += list(self.remote_logs(today))
            except Exception:
                pass
        # 같은 시각이면 '울림'을 뒤에 둔다 → 한 기기라도 울렸으면 '울림'
        rows.sort(key=lambda r: (r["occurred_at"], r["result"] == "PLAYED"))
        return rows

    def today_results(self, today):
        """오늘 각 일정의 마지막 결과 {schedule_id: (result, 다른 기기 이름 또는 None)}."""
        out = {}
        own = set()
        for r in self._today_logs(today):
            if r["schedule_id"] is None:
                continue
            sid = int(r["schedule_id"])
            missed = r["result"] == "MISSED"
            if missed and out.get(sid, (None,))[0] == "PLAYED":
                continue   # 한 기기라도 울렸으면 '울림'
            mine = r.get("device_name") is None
            if mine or sid not in own:   # 이 기기 기록이 있으면 그것을 보여 준다
                out[sid] = (r["result"], r.get("device_name"))
            if mine and not missed:   # 어제 종의 '놓침'이 오늘 다른 기기의 '울림'을 막지 않게
                own.add(sid)
        return out

    def played_count(self, today):
        """오늘 울린 종 수. 여러 기기가 같은 종을 같은 분에 울렸으면 한 번으로 센다."""
        seen = set()
        for r in self._today_logs(today):
            if r["result"] == "PLAYED":
                seen.add((r["schedule_id"], r.get("schedule_name"), r["occurred_at"][:16]))
        return len(seen)

    def _ring(self, ev, forced, detail=None, raise_on_error=False):
        """울리고 기록한다. 소리를 냈으면 True."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            p = sound_file_path(ev.sound_file_name)
            # 시간표 종인데 파일을 아직 받는 중이거나 지워졌으면 조용히 넘어가지 않고 기본 종으로 울린다
            no_file = ev.schedule_id is not None and not _has_sound(p)
            if no_file:
                p = asset_path("sounds", "bell1.wav")
            self.player.play(str(p), ev.volume, ev.sound_name)
            note = detail if detail is not None else ("forced" if forced else "")
            if no_file:
                note = f"{note} · {NO_SOUND_FILE}" if note else NO_SOUND_FILE
            self._log(now_str, ev, "PLAYED", note)
            if self.on_ring:
                try:
                    self.on_ring(ev, forced)
                except Exception:
                    pass
            if no_file:
                self._emit("default_sound", ev)
            return True
        except Exception as e:
            self._log(now_str, ev, "FAILED", f"{detail or 'forced'} · {e}" if forced else str(e))
            self._emit("failed", ev)
            if raise_on_error:
                raise
            return False
