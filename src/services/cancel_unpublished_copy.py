"""Cancel only this run's confirmed, unpublished copy after a rejected unpost."""
from ..api.client import BrightStaffingClient
from ..api.models import CompleteVacancy


async def cancel_unpublished_copy(client: BrightStaffingClient, complete: CompleteVacancy, new_id: str) -> bool:
    if str(complete.id) == str(new_id):
        return False
    snapshot = await client.get_vacancy_detail(new_id)
    detail = snapshot['detail']
    expected = complete.build_duplication_payload()
    for field in ['function', 'enterprise_id']:
        if not expected.get(field) or str(detail.get(field)) != str(expected[field]):
            return False
    if (detail.get('info_internal') or '') != (expected.get('info_internal') or ''):
        return False
    rows = snapshot.get('multiposting')
    if not isinstance(rows, list) or any(str(row.get('is_published')) == '1' for row in rows):
        return False
    if any(len([row for row in rows if str(row.get('uid')) == str(channel)]) != 1 for channel in [1, 3]):
        return False
    if str(detail.get('is_closed')) == '1':
        return True
    if str(detail.get('is_closed')) != '0':
        return False
    fresh = await client.get_vacancy_detail(new_id)
    if fresh['detail'] != detail or fresh.get('multiposting') != rows:
        return False
    response = await client.close_vacancy(new_id, 3, 'Niet-gepubliceerde kopie: bron geweigerd door VDAB')
    if not response.success:
        return False
    final = await client.get_vacancy_detail(new_id)
    return str(final['detail'].get('is_closed')) == '1'
