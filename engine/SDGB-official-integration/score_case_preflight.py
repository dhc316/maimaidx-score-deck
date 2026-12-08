"""Inspect this real case without consuming a QR or producing a guessed wire body.

Normal-client input completeness is distinct from server-side minimal field rules.
Unknown original judgements are never distributed, inferred as zero, or uploaded.
"""
import argparse
import json
from decimal import Decimal
from pathlib import Path
from official_allnet import ROOT, sha

CASE = ROOT / 'private/cases/music-1311-pending.json'
JUDGES = ('critical_perfect', 'perfect', 'great', 'good', 'miss')
KINDS = ('tap', 'hold', 'slide', 'touch', 'break')


def check_matrix(matrix, totals, chart_total, category_counts=None):
    if not isinstance(matrix, dict) or set(matrix) != set(KINDS):
        return False, '缺少 TAP/HOLD/SLIDE/TOUCH/BREAK 的真实分项判定'
    columns = dict.fromkeys(JUDGES, 0)
    for kind in KINDS:
        row = matrix[kind]
        if not isinstance(row, dict) or set(row) != set(JUDGES):
            return False, '分项判定字段不完整'
        for judge in JUDGES:
            number = row[judge]
            if type(number) is not int or number < 0:
                return False, '分项判定必须是真实的非负整数，不能用空值或布尔值替代'
            columns[judge] += number
        if category_counts is not None and sum(row.values()) != category_counts.get(kind):
            return False, '分项判定的行合计与本地谱面类别数量不一致'
    if columns != totals or sum(columns.values()) != chart_total:
        return False, '分项判定与已给出的总计或谱面总数不一致'
    return True, None


def analyze(case, digest=None):
    totals = case['judge_totals']
    missing = []
    errors = []
    count = sum(totals.values())
    expected = case['catalog_match']['chart_notes']
    computed_dx = 3 * totals['critical_perfect'] + 2 * totals['perfect'] + totals['great']
    if count != expected:
        errors.append('总判定数与本地谱面不一致')
    if computed_dx != case['dx_score']:
        errors.append('总判定对应的 DX 分数不一致')
    valid_matrix, matrix_error = check_matrix(case.get('per_note_type_judges'), totals, expected,
                                             case['catalog_match'].get('judgement_category_counts'))
    if not valid_matrix:
        missing.append(matrix_error)
    if not case.get('packet_music_id_mapping_verified'):
        missing.append('需完成资源 ID 到实际请求 musicId 的映射核对')
    review = case.get('source_compatibility_review')
    source_reviewed = (isinstance(review, dict) and review.get('status') == 'VERIFIED'
                       and isinstance(review.get('evidence'), str) and bool(review['evidence'].strip()))
    warnings = []
    if not source_reviewed:
        warnings.append('原图 DX1.70／日文来源保持未知；按用户指示不以显示版本单独阻断，不改写来源')
    # Offline preparation and authenticated readiness are separate stages.
    # A fresh server baseline/loginId cannot exist before acquiring the QR.
    from profile_transfer import offline_plan, MODE
    plan = None
    try:
        plan = offline_plan(case)
    except ValueError as error:
        missing.append(str(error))
    review = case.get('reviewed_upload_plan')
    if not isinstance(review, dict) or review.get('mode') != MODE:
        missing.append('修订版资料透传及单曲差分的准备审核尚未完成；旧版已停用')
    if str(case.get('reviewed_upload_plan',{}).get('mode','')).startswith('KNOWN_REJECTED'):
        warnings.append('V2已被真实官服拒绝；写后成绩和资料一致未变，已停用重复扫码/提交')
    else:
        warnings.append('第一版最小请求已被拒绝；第二版的实际接收状态以本局真实回执为准')
    return dict(
        case_id=case['case_id'], case_sha256=digest,
        selected_profile='cabinet-2', music_id_as_reported=case['music_id'],
        catalog_native_music_id=case['catalog_match']['native_resource_music_id'],
        chart_type=case['chart_type'], difficulty=case['difficulty'],
        achievement=case['achievement'], local_achievement_1e4=int(Decimal(case['achievement']) * 10000),
        dx_score=case['dx_score'], chart_notes=expected, aggregate_judgements=count,
        aggregate_arithmetic_consistent=not errors,
        original_per_note_judgements_verified=valid_matrix,
        source_display_version=case.get('source_environment', {}).get('display_version'),
        source_compatibility_verified=source_reviewed,
        score_save_executor_implemented=True,
        preparation_stage=('OFFLINE_READY_FOR_AUTHENTICATION' if not errors and not missing else
                           'OFFICIAL_REJECTED_ANALYSIS_REQUIRED' if str(case.get('reviewed_upload_plan',{}).get('mode','')).startswith('KNOWN_REJECTED') else 'INCOMPLETE'),
        score_only_plan=plan, warnings=warnings,
        ready_to_request_qr=not errors and not missing,
        errors=errors, remaining_preparation=missing,
        completeness_rule='Revision 2: fresh 82-field profile projection plus best-score delta; explicit review of current-session metadata and fresh baseline recheck required. Not a complete native zero-track save; no fabricated telemetry.',
        qr_requested=False, player_login_started=False, score_upload_attempted=False)


def load_report(path=CASE):
    data = Path(path).read_bytes()
    return analyze(json.loads(data), sha(data))


def require_ready(path=CASE):
    report = load_report(path)
    if not report['ready_to_request_qr']:
        raise ValueError('这局单曲补传的离线准备尚未通过，不消耗十分钟登录码：' + '；'.join(report['errors'] + report['remaining_preparation']))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='本局实传准备检查，不联网、不请求二维码')
    parser.add_argument('--case', type=Path, default=CASE)
    args = parser.parse_args()
    report = load_report(args.case)
    (ROOT / 'evidence/music-1311-upload-preflight.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
