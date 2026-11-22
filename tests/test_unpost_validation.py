import copy
from unittest.mock import AsyncMock, MagicMock
import pytest
from src.api.client import BrightStaffingClient, VdabContentValidationError
from src.api.models import ApiResponse, Vacancy, CompleteVacancy
from src.api.vacancy import VacancyService
from src.config import ProcessorConfig
from src.services.processor import JobProcessor
from src.services.cancel_unpublished_copy import cancel_unpublished_copy


ERROR = {'status':'success','results':[{'status':'error','result':'Vies-check ondernemingsnummer in bedrijfsfiche is niet geldig'}]}


def setup_client():
    vacancy = Vacancy(id='100',title='Operator',raw_data={'uid':'100','function':'Operator','enterprise_id':'123','info_internal':'Byner: 135'})
    complete = CompleteVacancy(vacancy=vacancy)
    rows = {'200': {'detail':{'uid':'200','function':'Operator','enterprise_id':'123','info_internal':'Byner: 135','is_closed':'0'},
        'multiposting':[{'uid':'1','is_published':None},{'uid':'3','is_published':None}]}}
    client=MagicMock()
    client.get_vacancy_detail=AsyncMock(side_effect=lambda uid:copy.deepcopy(rows[uid]))
    async def close(uid,*args):
        rows[uid]['detail']['is_closed']='1'
        return ApiResponse(success=True,data={},status_code=200)
    client.close_vacancy=AsyncMock(side_effect=close)
    return client,complete,rows


@pytest.mark.asyncio
async def test_vies_validation_is_preserved_not_reported_as_session_failure():
    client=MagicMock()
    client.delete_multiposting_vacancy=AsyncMock(return_value=ApiResponse(success=False,data=ERROR,status_code=200))
    with pytest.raises(VdabContentValidationError,match='Vies-check'):
        await VacancyService(client).delete_multiposting_vacancy('100',3)
    assert BrightStaffingClient.is_vdab_content_rejection(ERROR)


@pytest.mark.asyncio
async def test_offline_does_not_retry_explicit_content_validation(state_manager):
    client,_,_=setup_client()
    processor=JobProcessor(client,ProcessorConfig(),state_manager,dry_run=False)
    processor._job_logger=MagicMock()
    processor.vacancy_service.delete_multiposting_vacancy=AsyncMock(side_effect=VdabContentValidationError('VIES invalid'))
    processor._ensure_web_session=AsyncMock()
    with pytest.raises(VdabContentValidationError):await processor._step_offline(Vacancy(id='100',title='Operator'))
    assert processor.vacancy_service.delete_multiposting_vacancy.await_count==1
    processor._ensure_web_session.assert_not_awaited()


@pytest.mark.asyncio
async def test_only_confirmed_unpublished_copy_can_be_cancelled():
    client,complete,rows=setup_client()
    assert await cancel_unpublished_copy(client,complete,'200')
    client.close_vacancy.assert_awaited_once_with('200',3,'Niet-gepubliceerde kopie: bron geweigerd door VDAB')
    assert rows['200']['detail']['is_closed']=='1'


@pytest.mark.asyncio
@pytest.mark.parametrize('case',['published','customer','marker','missing_channel','changed','original'])
async def test_ambiguous_or_published_copy_is_never_closed(case):
    client,complete,rows=setup_client()
    new_id='200'
    if case=='published':rows['200']['multiposting'][0]['is_published']='1'
    if case=='customer':rows['200']['detail']['enterprise_id']='999'
    if case=='marker':rows['200']['detail']['info_internal']='Different identity'
    if case=='missing_channel':rows['200']['multiposting']=[]
    if case=='changed':
        fresh=copy.deepcopy(rows['200']);fresh['detail']['function']='Changed by recruiter'
        client.get_vacancy_detail=AsyncMock(side_effect=[copy.deepcopy(rows['200']),fresh])
    if case=='original':new_id='100'
    assert not await cancel_unpublished_copy(client,complete,new_id)
    client.close_vacancy.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('cleanup_ok',[True,False])
async def test_full_batch_continues_after_validation_only_when_copy_is_confirmed_closed(state_manager,cleanup_ok):
    client,complete,rows=setup_client()
    if not cleanup_ok: rows['200']['multiposting'][0]['is_published']='1'
    processor=JobProcessor(client,ProcessorConfig(batch_size=1),state_manager,dry_run=False)
    processor._run_id='vies-batch';processor._job_logger=MagicMock()
    await state_manager.start_run(processor._run_id,2)
    for uid in ['100','101']:await state_manager.add_vacancy_record(processor._run_id,uid)
    processor._step_fetch=AsyncMock(return_value=complete)
    processor._step_backup_documents=AsyncMock()
    processor._step_duplicate=AsyncMock(return_value='200')
    processor._step_open=AsyncMock();processor._step_update_province=AsyncMock()
    processor._step_offline=AsyncMock(side_effect=VdabContentValidationError('VIES invalid'))
    processor._step_close=AsyncMock();processor._step_multipost=AsyncMock()
    original=processor._process_single
    async def process(vacancy):
        if vacancy.id=='101':
            from src.services.processor import ProcessingResult
            return ProcessingResult(original_vacancy_id='101',success=True,new_vacancy_id='201')
        return await original(vacancy)
    processor._process_single=AsyncMock(side_effect=process)
    result=await processor._process_vacancies([Vacancy(id='100',title='Operator'),Vacancy(id='101',title='Second')])
    assert result.successful==(1 if cleanup_ok else 0)
    assert processor._process_single.await_count==(2 if cleanup_ok else 1)
    processor._step_close.assert_not_awaited();processor._step_multipost.assert_not_awaited()
    assert await state_manager.is_original_vacancy_processed('100') is (not cleanup_ok)
    assert ('VDAB content validation' if cleanup_ok else 'Publication failed') in result.results[0].error_message
    assert result.results[0].new_vacancy_id=='200'


@pytest.mark.asyncio
async def test_release_never_removes_a_different_attempt(state_manager):
    await state_manager.mark_original_vacancy_processed('100','run-a','200')
    await state_manager.release_cancelled_copy('100','run-b','200')
    await state_manager.release_cancelled_copy('100','run-a','999')
    assert await state_manager.is_original_vacancy_processed('100')
    await state_manager.release_cancelled_copy('100','run-a','200')
    assert not await state_manager.is_original_vacancy_processed('100')
