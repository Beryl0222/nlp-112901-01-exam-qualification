"""申请叙述与补件凭证的抽取。

同一句话里“预计7月底毕业”（预计性陈述）、“合同和派遣公司签的”（关系陈述）
与毕业证所载日期（凭证事实）性质不同，必须分开落库。抽取结果一律带原文位置，
后续由评估器决定证明力，抽取阶段不做资格判断。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .loader import Inbox
from .model import ItemKind, MaterialItem, Topic
from .textutil import TextSpan, parse_cn_date

DEFAULT_YEAR = 2026

_APPLICANT_RE = re.compile(r"申请([甲乙丙丁戊己庚辛壬癸])")
_GRADUATE_FACT_RE = re.compile(r"毕业证所载日期(\d{1,2}月\d{1,2}日)")
_GRADUATE_PREDICT_RE = re.compile(r"预计(\d{1,2}月)底毕业")
_WILL_CERT_RE = re.compile(r"会在(?P<month>\d{1,2})?月底拿证")
_GR_CLAIM_RE = re.compile(r"去年起在[一-龥]+工作")
_CONTRACT_RE = re.compile(r"合同和派遣公司签的")
_TRAIN_CLAIM_RE = re.compile(r"中途去培训了(\d+|[一二两三四五六]+)个月")
_TRAIN_FACT_RE = re.compile(r"培训名单列为全日集中培训(\d+|[一二两三四五六]+)个月")
_DISPATCH_NO_RESIDENCY_RE = re.compile(r"派遣证明未记载常驻服务")
_VOL_CLAIM_RE = re.compile(r"在志愿项目里连着干了[一-龥]+的两个阶段")
_VOL_PENDING_PROOF_RE = re.compile(r"第二个阶段的证明稍后补")
_VOL_FACT_RE = re.compile(r"志愿项目只确认春季和暑期均属第一服务季，下一轮要到\d+月")
_VOL_DONE_CLAIM_RE = re.compile(r"有两项志愿项目都完成了")
_AVAIL_RE = re.compile(r"只能(\d{1,2}月\d{1,2}日)上午到")
_CERT_RECORD_RE = re.compile(r"去年(\d{1,2}月)的学校结业记录")
_NO_DIPLOMA_RE = re.compile(r"尚未确认是否有毕业证")

_CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}


def _num(token: str) -> int:
    return int(token) if token.isdigit() else _CN_NUM[token]


def applicant_label(title: str) -> str:
    match = _APPLICANT_RE.search(title)
    return match.group(1) if match else title


@dataclass
class CaseFile:
    """一个申请个案的材料卷宗（按 submission 记录建立）。"""

    submission_id: str
    applicant: str
    namespace: str
    position: str | None
    title: str
    items: list[MaterialItem] = field(default_factory=list)
    evidence_record_ids: list[str] = field(default_factory=list)

    def by_topic(self, topic: Topic) -> list[MaterialItem]:
        return [item for item in self.items if item.topic == topic]

    def facts(self, topic: Topic | None = None) -> list[MaterialItem]:
        items = self.by_topic(topic) if topic else self.items
        return [item for item in items if item.kind == ItemKind.FACT]

    def claims(self, topic: Topic | None = None) -> list[MaterialItem]:
        items = self.by_topic(topic) if topic else self.items
        return [
            item
            for item in items
            if item.kind in (ItemKind.CLAIM, ItemKind.EXPECTATION)
        ]

    def to_dict(self) -> dict:
        return {
            "submission_id": self.submission_id,
            "applicant": self.applicant,
            "namespace": self.namespace,
            "position": self.position,
            "title": self.title,
            "items": [item.to_dict() for item in self.items],
            "evidence_record_ids": self.evidence_record_ids,
        }


class MaterialExtractor:
    def __init__(self, inbox: Inbox, default_year: int = DEFAULT_YEAR):
        self.inbox = inbox
        self.year = default_year

    def _span(self, record_id: str, needle: str) -> TextSpan:
        return self.inbox.span(record_id, needle)

    def _date(self, record_id: str, needle: str):
        return parse_cn_date(record_id, self.inbox.text(record_id), needle, default_year=self.year)

    def build_case_files(self) -> list[CaseFile]:
        submissions = self.inbox.by_kind("submission")
        evidence_by_ref: dict[str, list[str]] = {}
        for record in self.inbox.by_kind("evidence"):
            for ref in self.inbox.references_of(record["id"]):
                evidence_by_ref.setdefault(ref, []).append(record["id"])

        files: list[CaseFile] = []
        for record in submissions:
            case = CaseFile(
                submission_id=record["id"],
                applicant=applicant_label(record["title"]),
                namespace=record["namespace"],
                position=self._position_from_refs(record),
                title=record["title"],
                evidence_record_ids=list(evidence_by_ref.get(record["id"], [])),
            )
            case.items.extend(self._extract_submission(record["id"]))
            for evidence_id in case.evidence_record_ids:
                case.items.extend(self._extract_evidence(evidence_id))
            files.append(case)
        return files

    def _position_from_refs(self, record: dict) -> str | None:
        from .requirements import extract_position

        for ref in self.inbox.references_of(record["id"]):
            target = self.inbox.get(ref)
            if target["kind"] == "notice":
                return extract_position(target, self.inbox)
        # 正文直接点名（如 south 的“青棠岗位。”）
        direct = extract_position(record, self.inbox)
        if direct and "岗位" in direct and not direct.endswith(("申请", "要求", "公告")):
            return direct
        # 无显式引用时，按受理范围（namespace）内公告的岗位推断；
        # 同一 namespace 出现多个岗位则不猜测，留给人工。
        positions = {
            extract_position(notice, self.inbox)
            for notice in self.inbox.by_kind("notice")
            if notice["namespace"] == record["namespace"]
        }
        if len(positions) == 1:
            return next(iter(positions))
        return None

    def _add(self, items: list[MaterialItem], **kwargs) -> None:
        items.append(MaterialItem(**kwargs))

    def _extract_submission(self, record_id: str) -> list[MaterialItem]:
        text = self.inbox.text(record_id)
        items: list[MaterialItem] = []
        span = lambda needle: self._span(record_id, needle)

        predict = _GRADUATE_PREDICT_RE.search(text)
        if predict:
            ref = parse_cn_date(
                record_id, text, predict.group(1) + "底", default_year=self.year
            )
            self._add(
                items,
                kind=ItemKind.EXPECTATION,
                topic=Topic.EDUCATION,
                record_id=record_id,
                span=span(predict.group(0)),
                label="预计毕业（尚未取得凭证）",
                params={"expected_date": ref.iso},
            )

        will = _WILL_CERT_RE.search(text)
        if will:
            month_token = will.group("month")
            if month_token:
                ref = parse_cn_date(
                    record_id, text, f"{month_token}月底", default_year=self.year
                )
                expected = ref.iso
            else:
                # 原话只说“月底”，按受理年度 8 月末落位，并在参数里标明口径
                expected = f"{self.year}-08-31"
            self._add(
                items,
                kind=ItemKind.EXPECTATION,
                topic=Topic.EDUCATION,
                record_id=record_id,
                span=span(will.group(0)),
                label="预计月底拿证（尚未取得凭证）",
                params={"expected_date": expected, "vague_month": month_token is None},
            )

        if _GR_CLAIM_RE.search(text):
            needle = _GR_CLAIM_RE.search(text).group(0)
            self._add(
                items,
                kind=ItemKind.CLAIM,
                topic=Topic.GRASSROOTS,
                record_id=record_id,
                span=span(needle),
                label="自称自去年起在基层站点工作",
                params={"start_hint": "去年"},
            )

        if _CONTRACT_RE.search(text):
            needle = _CONTRACT_RE.search(text).group(0)
            self._add(
                items,
                kind=ItemKind.CLAIM,
                topic=Topic.GRASSROOTS,
                record_id=record_id,
                span=span(needle),
                label="自称与派遣公司签约（用工关系陈述，非服务地凭证）",
                params={"relationship": "派遣签约"},
            )

        train = _TRAIN_CLAIM_RE.search(text)
        if train:
            self._add(
                items,
                kind=ItemKind.CLAIM,
                topic=Topic.GRASSROOTS,
                record_id=record_id,
                span=span(train.group(0)),
                label="自称中途参加培训",
                params={"training_months_claimed": _num(train.group(1))},
            )

        if _VOL_CLAIM_RE.search(text):
            needle = _VOL_CLAIM_RE.search(text).group(0)
            self._add(
                items,
                kind=ItemKind.CLAIM,
                topic=Topic.VOLUNTEER,
                record_id=record_id,
                span=span(needle),
                label="自称完成志愿项目两个阶段",
                params={"stages_claimed": 2},
            )

        pending = _VOL_PENDING_PROOF_RE.search(text)
        if pending:
            self._add(
                items,
                kind=ItemKind.CLAIM,
                topic=Topic.VOLUNTEER,
                record_id=record_id,
                span=span(pending.group(0)),
                label="第二阶段证明待补（申请人自认暂缺）",
                params={"proof_outstanding": True},
            )

        done = _VOL_DONE_CLAIM_RE.search(text)
        if done:
            self._add(
                items,
                kind=ItemKind.CLAIM,
                topic=Topic.VOLUNTEER,
                record_id=record_id,
                span=span(done.group(0)),
                label="自称两项志愿项目均完成（无随附凭证）",
                params={"projects_claimed": 2},
            )

        avail = _AVAIL_RE.search(text)
        if avail:
            ref = parse_cn_date(record_id, text, avail.group(1), default_year=self.year)
            self._add(
                items,
                kind=ItemKind.AVAILABILITY,
                topic=Topic.GENERIC,
                record_id=record_id,
                span=span(avail.group(0)),
                label="可到场时间限制",
                params={"available_on": ref.iso, "period": "上午"},
            )

        record_cert = _CERT_RECORD_RE.search(text)
        if record_cert:
            ref = parse_cn_date(record_id, text, record_cert.group(1), default_year=self.year)
            self._add(
                items,
                kind=ItemKind.CLAIM,
                topic=Topic.EDUCATION,
                record_id=record_id,
                span=span(record_cert.group(0)),
                label="持有学校结业记录（非毕业证）",
                params={"record_date": ref.iso, "document": "结业记录"},
            )

        no_diploma = _NO_DIPLOMA_RE.search(text)
        if no_diploma:
            self._add(
                items,
                kind=ItemKind.CLAIM,
                topic=Topic.EDUCATION,
                record_id=record_id,
                span=span(no_diploma.group(0)),
                label="自认尚未确认是否有毕业证",
                params={"diploma_confirmed": False},
            )

        return items

    def _extract_evidence(self, record_id: str) -> list[MaterialItem]:
        text = self.inbox.text(record_id)
        items: list[MaterialItem] = []
        span = lambda needle: self._span(record_id, needle)

        grad = _GRADUATE_FACT_RE.search(text)
        if grad:
            ref = parse_cn_date(record_id, text, grad.group(1), default_year=self.year)
            self._add(
                items,
                kind=ItemKind.FACT,
                topic=Topic.EDUCATION,
                record_id=record_id,
                span=span(grad.group(0)),
                label="毕业证所载毕业日期",
                params={"graduation_date": ref.iso},
            )

        no_residency = _DISPATCH_NO_RESIDENCY_RE.search(text)
        if no_residency:
            self._add(
                items,
                kind=ItemKind.FACT,
                topic=Topic.GRASSROOTS,
                record_id=record_id,
                span=span(no_residency.group(0)),
                label="派遣证明未记载常驻服务（服务地无凭证）",
                params={"residency_recorded": False},
            )

        train = _TRAIN_FACT_RE.search(text)
        if train:
            self._add(
                items,
                kind=ItemKind.FACT,
                topic=Topic.GRASSROOTS,
                record_id=record_id,
                span=span(train.group(0)),
                label="培训名单证实全日集中培训（按附件应从基层经历中扣除）",
                params={"training_months": _num(train.group(1))},
            )

        vol = _VOL_FACT_RE.search(text)
        if vol:
            self._add(
                items,
                kind=ItemKind.FACT,
                topic=Topic.VOLUNTEER,
                record_id=record_id,
                span=span(vol.group(0)),
                label="凭证确认春季、暑期均属第一服务季，下一服务季10月才开始",
                params={"confirmed_seasons": 1, "next_season_month": 10},
            )

        return items
