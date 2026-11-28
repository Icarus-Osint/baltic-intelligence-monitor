"""Modular Markdown renderers and atomic text writing for Gemini and Mistral reports."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any


def write_text_atomic(
    target_path: Path,
    content: str,
    *,
    allow_overwrite: bool = True,
) -> Path:
    """Atomically write UTF-8 text to target_path using a sibling temp file, fsync, and os.replace."""
    if not allow_overwrite and target_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing output file: {target_path}")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_path.parent,
            prefix=f".{target_path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if not allow_overwrite and target_path.exists():
            raise FileExistsError(f"Refusing to overwrite existing output file: {target_path}")
        os.replace(tmp_path, target_path)
        tmp_path = None
        return target_path
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _fmt_token(val: Any) -> str:
    return "unknown" if val is None else str(val)


def _fmt_cost(meta: dict[str, Any]) -> str:
    est = meta.get("estimated_cost_usd")
    if est is None:
        return f"unknown ({meta.get('cost_status', 'unknown_pricing')})"
    return f"${est}"


def render_consolidated_markdown(consolidated: dict[str, Any], audit: dict[str, Any]) -> str:
    """Render safeguarded consolidated structured dataset + deterministic audit into Markdown."""
    meta = consolidated["meta"]
    acc = consolidated["accounting"]
    counts = consolidated["summary_counts"]
    tiers = counts["relevance_tiers"]
    insp_counts = counts.get("inspection_states") or {}
    provider_slug = str(meta.get("provider") or "mistral").strip().lower()
    provider_label = "Gemini" if provider_slug == "gemini" else "Mistral"

    lines = [
        f"# {provider_label} OSINT Güvenli İş Akışı Raporu ({meta.get('mode_label', 'Safeguarded Run')})",
        "",
        f"- **Sağlayıcı / Çalışma Modu / Şema Sürümü:** `{provider_slug}` / `{meta.get('execution_mode', 'live_structured_llm')}` / `{consolidated.get('schema_version', 'mistral_osint_v3_candidate_id')}`",
        f"- **Çalıştırma Tarihi:** {meta.get('run_date')} (Pencere: {meta.get('start_date')} – {meta.get('end_date')})",
        f"- **Model (İstenen / Gerçekleşen):** `{meta.get('requested_model')}` / `{meta.get('actual_model')}`",
        f"- **Toplam Aday / Parti Sayısı:** `{acc['total_input_candidates']}` aday | `{audit['total_batches_executed']}/{audit['total_batches_planned']}` parti (parti boyutu=`{meta.get('batch_size')}`)",
        (
            f"- **Token / Tahmini Maliyet:** prompt=`{_fmt_token(meta.get('prompt_tokens'))}`, "
            f"completion=`{_fmt_token(meta.get('completion_tokens'))}`, total=`{_fmt_token(meta.get('total_tokens'))}` | "
            f"maliyet=`{_fmt_cost(meta)}` (tavan=`${meta.get('max_total_cost_usd')}`)"
        ),
        (
            f"- **Tam Aday Muhasebesi:** ayrıştırılan=`{acc.get('parsed_record_count', acc['validated_count'] + acc['rejected_or_incomplete_count'])}`, "
            f"doğrulanan=`{acc['validated_count']}` (temiz=`{acc.get('clean_validated_count', acc['validated_count'])}`, "
            f"inceleme_gerekli=`{acc.get('review_required_count', counts.get('review_flagged_records', 0))}`), "
            f"reddedilen/eksik=`{acc['rejected_or_incomplete_count']}` (hard_hata=`{acc.get('unresolved_hard_error_count', 0)}`), "
            f"işlenmeyen=`{acc['unprocessed_count']}` | hesaplanan=`{acc['accounted_total']}/{acc['total_input_candidates']}` "
            f"| invariant=`{'PASS' if acc['accounting_check_passed'] else 'FAIL'}`"
        ),
        f"- **Tez İlişki Dağılımı:** `Direct={tiers.get('Direct', 0)}`, `Indirect={tiers.get('Indirect', 0)}`, `Background={tiers.get('Background', 0)}`, `Irrelevant={tiers.get('Irrelevant', 0)}` (koruma düşürmesi=`{counts['relevance_overclaims_downgraded']}`)",
    ]
    if insp_counts:
        lines.append(
            f"- **Sayfa Denetim Durumu Dağılımı:** `inspected={insp_counts.get('inspected', 0)}`, "
            f"`not_inspected={insp_counts.get('not_inspected', 0)}`, `inaccessible={insp_counts.get('inaccessible', 0)}`"
        )
    if meta.get("historical_live_cost_usd") is not None:
        lines.append(
            f"- **Tarihsel Canlı API Kullanımı / Maliyeti (Tekrar Maliyeti $0.0):** "
            f"prompt=`{_fmt_token(meta.get('historical_live_prompt_tokens'))}`, "
            f"completion=`{_fmt_token(meta.get('historical_live_completion_tokens'))}`, "
            f"total=`{_fmt_token(meta.get('historical_live_total_tokens'))}`, "
            f"maliyet=`${meta.get('historical_live_cost_usd')}`"
        )
    lines.append(
        f"- **İnceleme Gerektiren (Review Flag) / Çelişkili Özet:** `{counts.get('review_flagged_records', 0)}` kayıt / `{counts.get('contradictory_summary_flags', 0)}` bayrak"
    )
    if meta.get("unknown_pricing_disclaimer"):
        lines.append(f"- **Maliyet Uyarısı:** {meta['unknown_pricing_disclaimer']}")
    gaps = meta.get("coverage_gaps") or []
    if gaps:
        gap_summary = ", ".join(f"{g.get('category', '?')}({g.get('status', '?')})" for g in gaps)
        lines.append(f"- **GDELT Kapsam Boşlukları:** `{len(gaps)}` kategori (`{gap_summary}`)")

    lines.extend([
        "",
        "## Genel Değerlendirme (Deterministik Doğrulama Özeti)",
        consolidated["executive_summary"],
    ])
    raw_model_summary = str(consolidated.get("model_raw_executive_summary") or "").strip()
    if raw_model_summary:
        lines.extend([
            "",
            "### Ham Model Özeti (Doğrulanmamış Model Çıktısı — Referans Amaçlı)",
            f"> {raw_model_summary}",
        ])
    lines.extend([
        "",
        "## Resmî Birincil Belge Boşluk Notu",
        consolidated["official_document_gap_note"],
        "",
        "---",
        "",
        f"## Doğrulanmış ve Provenansı Kilitli Kayıtlar ({len(consolidated['validated_records'])})",
        "",
    ])

    for idx, rec in enumerate(consolidated["validated_records"], start=1):
        cid_prefix = f"[{rec['candidate_id']}] " if rec.get("candidate_id") else ""
        lines.extend([
            f"### {idx}. {cid_prefix}{rec['original_title']}",
            f"- **Orijinal URL:** {rec['original_url']}",
        ])
        if rec.get("final_url") and rec["final_url"] != rec["original_url"]:
            lines.append(f"- **Yönlendirilmiş Son URL:** {rec['final_url']}")
        if rec.get("normalized_title"):
            lines.append(f"- **Model Başlık Önerisi (Ayrı Saklandı):** {rec['normalized_title']}")
        insp_state = str(rec.get("inspection_state") or "not_inspected")
        insp_label = {
            "inspected": "inspected (sayfa otomatik incelendi)",
            "not_inspected": "not_inspected (henüz incelenmedi — denetim sınırı dışında)",
            "inaccessible": "inaccessible (otomatik erişim başarısız)",
        }.get(insp_state, insp_state)
        lines.extend([
            f"- **Yayıncı / Alan Adı / Ülke:** {rec['publisher']} (`{rec['publisher_domain']}`) / `{rec['publisher_country']}`",
            f"- **Yayın Dili / GDELT Kategorisi:** `{rec['publication_language']}` / `{rec['discovery_category']}`",
            f"- **Yayın Tarihi (Sayfa) / GDELT Görülme:** `{rec['publication_date']}` / `{rec['gdelt_seen_date']}` | **Olay Tarihi:** `{rec['event_date']}`",
            f"- **Kaynak Türü:** `{rec['source_type']}` | **Resmî Birincil Belge:** `{rec['is_primary_official_document']}`",
            f"- **Coğrafi İlişki:** {', '.join(rec.get('geographic_relevance') or [])}",
            f"- **Sayfa Denetim Durumu:** `{insp_label}`",
            f"- **Sayfa Erişim Doğrulaması:** `{rec['page_access_verification_status']}` ({rec['page_access_status'] or 'bilgi yok'})",
            f"- **Olgusal İddia Doğrulaması:** `{rec['factual_claim_verification_status']}`",
            f"- **Tez İlişki Düzeyi:** `{rec['thesis_relevance_tier']}` (`{rec['thesis_relevance_tier_tr']}`) — model={rec['thesis_relevance_tier_model']}",
        ])
        if rec.get("needs_review"):
            lines.append(f"- **İnceleme Bayrağı (`needs_review=True`):** `{', '.join(rec.get('review_flags') or [])}`")
        if rec.get("relevance_guardrail_note"):
            lines.append(f"- **Tez Koruma Notu:** {rec['relevance_guardrail_note']}")
        if rec.get("provenance_corrections"):
            lines.append(f"- **Provenans Kilidi Düzeltmeleri:** {', '.join(rec['provenance_corrections'])}")
        lines.extend([
            f"- **İçerik Özeti:** {rec['content_summary']}",
            f"- **Tezle İlişkisi:** {rec['thesis_relevance']}",
            f"- **Güvenilirlik Notu:** {rec['reliability_notes']}",
            "",
        ])

    if consolidated["rejected_or_incomplete_records"]:
        lines.extend(["---", "", f"## Reddedilen veya Eksik Kayıtlar ({len(consolidated['rejected_or_incomplete_records'])})", ""])
        for item in consolidated["rejected_or_incomplete_records"]:
            cpref = f"[{item['candidate_id']}] " if item.get("candidate_id") else ""
            q_geo = item.get("quarantined_geographic_claims") or []
            q_note = f" | Karantinadaki Coğrafi İddialar: `{', '.join(q_geo)}`" if q_geo else ""
            lines.append(f"- **{cpref}{item['original_title']}** ({item['original_url']}) — Nedenler: `{', '.join(item['reasons'])}`{q_note}")
        lines.append("")

    if consolidated["unprocessed_records"]:
        lines.extend(["---", "", f"## İşlenmeden Korunan Kayıtlar ({len(consolidated['unprocessed_records'])})", ""])
        for item in consolidated["unprocessed_records"]:
            cpref = f"[{item['candidate_id']}] " if item.get("candidate_id") else ""
            lines.append(f"- **{cpref}{item['original_title']}** ({item['original_url']}) — Nedenler: `{', '.join(item['reasons'])}`")
        lines.append("")

    lines.extend(["---", "", "## Tez İçin Öncelikli Bağlantılar"])
    for u in consolidated.get("top_5_valuable_urls") or []:
        lines.append(f"- {u}")

    lines.extend(["", "## Yeni Kaynaklara Dayalı Araştırma Soruları"])
    for q in consolidated.get("research_questions") or []:
        lines.append(f"- {q}")

    lines.extend(["", "## Antigravity Doğrulama Öncelikleri"])
    for p in consolidated.get("verification_priorities") or []:
        lines.append(f"- {p}")

    lines.extend([
        "",
        "---",
        "",
        "## Deterministik Denetim Özeti",
        f"- Yürütülen Parti: `{audit['total_batches_executed']}/{audit['total_batches_planned']}` | Tam Geçen Parti: `{audit['batches_passed']}` | Uyarılı Parti: `{audit['batches_with_issues']}`",
        f"- Toplam Hard Hata: `{audit['total_hard_errors']}`",
        f"- Provenans Kilidi Düzeltmesi: `{audit['total_provenance_corrections']}`",
        f"- Tez İlgi Aşırı-İddia Düşürmesi (`Direct` guard): `{audit['total_relevance_downgrades']}`",
        f"- İnceleme Bayrağı / Çelişkili Özet Sayısı: `{audit.get('total_review_flagged_records', 0)}` / `{audit.get('total_contradictory_summary_flags', 0)}`",
        f"- Uydurma / Eşleşmeyen Model Çıktısı Engeli: `{audit['fabricated_output_count']}`",
    ])
    return "\n".join(lines) + "\n"


def render_mistral_legacy_markdown(
    report_content: str,
    *,
    run_date: str,
    requested_model: str,
    actual_model: str,
    finish_reason: str,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    total_tokens: int | None,
    estimated_cost_usd: float | None,
    unmatched_urls: list[str],
    is_sample: bool,
) -> str:
    """Render preserved Mistral legacy unstructured Markdown report."""
    header = (
        f"# Mistral OSINT Source Discovery ({'Sample Run' if is_sample else 'Full Run'})\n\n"
        f"- Çalıştırma tarihi: {run_date}\n"
        f"- Model: `{requested_model}` / `{actual_model}` | Finish Reason: `{finish_reason}`\n"
        f"- Token: prompt=`{_fmt_token(prompt_tokens)}`, completion=`{_fmt_token(completion_tokens)}`, total=`{_fmt_token(total_tokens)}` | Tahmini maliyet (USD): `{estimated_cost_usd if estimated_cost_usd is not None else 'unknown'}`\n"
        f"- URL denetimi: `{'PASS' if not unmatched_urls else f'WARN ({len(unmatched_urls)})'}`\n\n---\n\n"
    )
    return header + report_content.strip() + "\n"


def render_gemini_legacy_markdown(
    report_content: str,
    *,
    run_date: str,
    start_date: str,
    end_date: str,
    model: str,
    candidate_count: int,
) -> str:
    """Render preserved Gemini legacy Free-Tier Markdown report verbatim."""
    header = (
        "# Gemini Free-Tier OSINT Source Discovery\n\n"
        f"- Çalıştırma tarihi: {run_date}\n"
        f"- Araştırma penceresi: {start_date} – {end_date} (dahil)\n"
        f"- Model: `{model}`\n"
        f"- Aday sayısı: {candidate_count}\n"
        f"- Kaynak keşif altyapısı: GDELT DOC 2.0 API\n\n"
        "> **Yöntem sınırı:** Bu çıktı GDELT indeksindeki haber adaylarının otomatik keşfi ve Gemini ile ön sınıflandırılmasıdır. Deep Research değildir. GDELT tüm resmî belgeleri veya haberleri kapsamaz. Otomatik HTTP sayfa kontrolü, kaynağın iddialarının doğruluğunu kanıtlamaz. Antigravity her seçili orijinal kaynağı ayrıca açıp incelemelidir.\n\n---\n\n"
    )
    return header + report_content.strip() + "\n"
