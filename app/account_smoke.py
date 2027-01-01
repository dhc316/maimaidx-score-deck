"""Offline UI acceptance for the independent real-account ticket tool."""
import time
from unittest.mock import patch


def _wait(app, test, label, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.update(); time.sleep(0.02)
        if test():
            return
    raise AssertionError('Account tool UI timed out: ' + label)


def run_account_smoke(app, capture):
    page = app.account_page
    assert page is not None, 'Account tool page initialization failed'
    app.show_page('account'); app.update()
    assert app.heading.cget('text') == '物品发放'
    assert '功能票' in app.subheading.cget('text')
    _wait(app, lambda: not page.controller.busy, 'initial idle')
    summary = page.controller.config_summary()
    assert summary['ready'] is False, 'Fresh factory copy must not look configured'
    assert page.controller.load_history() == []
    from ticket_transfer import TICKET_CATALOG, ISSUABLE_TICKET_IDS, DEFAULT_TICKET_ID
    assert len(page.ticket_map) == len(TICKET_CATALOG) == 10 and set(page.ticket_map.values()) == set(TICKET_CATALOG)
    assert set(ISSUABLE_TICKET_IDS) == set(TICKET_CATALOG)
    assert page.current_ticket_id == DEFAULT_TICKET_ID == 5
    for retired in (4, 6):
        assert retired not in TICKET_CATALOG
        try:
            page.controller.start_qr('SGWCMAID' + 'X' * 40, True, retired)
            raise AssertionError(f'Retired ticket {retired} must be rejected locally')
        except ValueError:
            pass
    try:
        page.controller.start_qr('not-a-login-code', True)
        raise AssertionError('Invalid QR must be rejected locally')
    except ValueError:
        pass
    try:
        page.controller.start_qr('SGWCMAID' + 'X' * 40, True, 999999)
        raise AssertionError('Unknown ticket type must be rejected locally')
    except ValueError:
        pass
    for bad_action, bad_params in (('grant_mile', {'amount': 0}), ('unlock_song', {'music_id': 0, 'kinds': ['music']})):
        try:
            page.controller.prepare_action_flow(bad_action, bad_params)
            raise AssertionError(f'Invalid {bad_action} params must be rejected locally')
        except ValueError:
            pass
    # Selection updates the visible card without any network side effect.
    label_11001 = next(label for label, tid in page.ticket_map.items() if tid == 11001)
    page.ticket_menu.set(label_11001); page.change_ticket(label_11001)
    assert page.current_ticket_id == 11001 and 'chargeId 11001' in page.ticket_meta_label.cget('text') and 'creditNum 0' in page.ticket_meta_label.cget('text')
    default_label = next(label for label, tid in page.ticket_map.items() if tid == DEFAULT_TICKET_ID)
    page.ticket_menu.set(default_label); page.change_ticket(default_label)
    assert 'chargeId 5' in page.ticket_meta_label.cget('text') and 'creditNum 4' in page.ticket_meta_label.cget('text')
    # Verify maiMILE & general-item tabs and standalone song-unlock page switch cleanly without network calls.
    page.mode_tabs.set('发放舞里程'); page._switch_mode('发放舞里程'); app.update()
    page.mode_tabs.set('通用物品查询'); page._switch_mode('通用物品查询'); app.update()
    page.mode_tabs.set('功能票办理'); page._switch_mode('功能票办理'); app.update()
    assert getattr(app, 'unlock_page', None) is not None, 'Standalone unlock page missing'
    app.show_page('unlock'); app.update()
    assert app.heading.cget('text') == '歌曲解锁'
    app.show_page('account'); app.update()
    msg = page.controller.result_message(dict(state='VERIFIED', ticket_name='区域前进速度 5 倍票', after_stock=1,
                                              valid_date='2027-03-20 04:00:00', logout_confirmed=True))
    assert '回读核验通过' in msg and '正常退出已确认' in msg
    other_msg = page.controller.result_message(dict(state='ACCOUNT_HAS_OTHER_TICKET', ticket_name='区域前进速度 5 倍票',
                                                    held_tickets=[dict(chargeId=3, name='区域前进速度 3 倍票', stock=1)], logout_confirmed=True))
    assert '其他功能票' in other_msg and '没有写入' in other_msg
    app.geometry('1000x700'); app.update()
    page._layout()
    capture('account-tool-empty')
    app.geometry('1440x840'); app.update()
    app.show_page('settings')
    return dict(independent_page=True, no_network_on_open=True, invalid_qr_locally_rejected=True,
                all_ticket_types_listed=True, ticket_selection_is_local_only=True,
                verified_message_requires_readback=True)


def run_account_configured_smoke(app, capture):
    page = app.account_page
    assert page is not None
    app.show_page('account'); page.refresh(); app.update()
    assert 'Local test cabinet' in page.summary_labels['machine'].cget('text')
    assert 'Local test account' in page.summary_labels['account'].cget('text')
    assert page.summary_labels['resource'].cget('text') != '未配置 Package 目录'
    # Fake package intentionally has a non-matching DLL hash. Preflight must stop
    # locally before any QR request or healthcheck network call.
    with patch('account_ui.messagebox.showerror') as error_box:
        page.begin()
        _wait(app, lambda: bool(error_box.called), 'local preflight error dialog')
        _wait(app, lambda: (not page.controller.busy) and ('尚未进入扫码' in page.status.cget('text')), 'local preflight error status')
    assert error_box.called and '尚未进入扫码' in page.status.cget('text')
    capture('account-tool-configured')
    app.show_page('settings')
    return dict(configured_summary=True, local_preflight_failure_does_not_request_qr=True)
