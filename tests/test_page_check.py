import hashlib
import json
import math
import stat
import sys
from pathlib import Path

import pytest

pdfium = pytest.importorskip('pypdfium2')
Image = pytest.importorskip('PIL.Image')

from local_vector_batch.cli import main
from local_vector_batch.page_check import (MAX_ITEMS_PER_PAGE, askmill_support, judge, normalize, parse_answers,
                                           plan_check, printed_text_confirms, request_for, response_schema, run_check,
                                           schema_sha256, token_limit)


RUNNER = r'''#!{python}
import hashlib, json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args == ['--version']:
    print('askmill ' + os.environ.get('STAND_IN_VERSION', '0.1.0a8'))
    sys.exit(0)
store = Path(args[args.index('--store') + 1])
batch = json.loads(Path(args[args.index('--request') + 1]).read_text())
log = Path(os.environ['STAND_IN_LOG'])
with log.open('a') as handle:
    handle.write(json.dumps(dict(args=args, batch=batch)) + '\n')
mode = os.environ.get('STAND_IN_MODE', '')
if mode == 'busy':
    print(json.dumps(dict(status='busy', error='Device lease is held')))
    sys.exit(2)
answers = json.loads(os.environ['STAND_IN_ANSWERS'])
results = []
store.mkdir(parents=True, exist_ok=True)
for request in batch['requests']:
    receipt = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    (store / (receipt + '.json')).write_text('{}')
    complete = mode != 'incomplete'
    valid = mode != 'schema_invalid'
    status = 'incomplete' if not complete else 'completed' if valid else 'schema_invalid'
    results.append(dict(schema_version='askmill.result.v2', status=status, complete=complete,
                        text=json.dumps(dict(answers=answers)), model='stand-in', revision='r1',
                        receipt_id=receipt, session_id='s1', domain_acceptance='unverified',
                        response_validation=dict(schema_sha256=request['response_schema']['sha256'], valid=valid,
                                                 errors=[] if valid else ['/answers:type'])))
final = 'incomplete' if mode == 'incomplete' else 'schema_invalid' if mode == 'schema_invalid' else 'completed'
print(json.dumps(dict(status=final, results=results)))
sys.exit({'incomplete': 3, 'schema_invalid': 4}.get(mode, 0))
'''


def make_pdf(path, pages=2):
    images = [Image.new('RGB', (200, 300), 'white') for _ in range(pages)]
    images[0].save(path, 'PDF', resolution=72, save_all=True, append_images=images[1:])
    return path


@pytest.fixture
def job(tmp_path, monkeypatch):
    runner = tmp_path / 'askmill'
    runner.write_text(RUNNER.replace('{python}', sys.executable))
    runner.chmod(runner.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / 'calls.jsonl'
    monkeypatch.setenv('STAND_IN_LOG', str(log))
    monkeypatch.setenv('STAND_IN_ANSWERS', json.dumps([
        dict(id='q1', status='printed', value='उ0 प्र0', quote='राज्य उ0 प्र0'),
        dict(id='q2', status='printed', value='999', quote='Total 999'),
    ]))
    pdf = make_pdf(tmp_path / 'a.pdf')
    items = tmp_path / 'items.jsonl'
    rows = [dict(id='a', pdf=str(pdf), page=1, field='state', value='उ०  प्र०'),
            dict(id='b', pdf=str(pdf), page=1, question='What is the total?', value='998')]
    items.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))
    return dict(runner=runner, log=log, pdf=pdf, items=items, output=tmp_path / 'out')


def calls(job):
    return [json.loads(l) for l in job['log'].read_text().splitlines()] if job['log'].exists() else []


def results(job):
    return {r['id']: r for r in map(json.loads, (job['output'] / 'results.jsonl').read_text().splitlines())}


def check(job):
    return run_check(job['items'], job['output'], askmill=job['runner'])


def test_normalize_whitespace_and_hindi_abbreviation_zero_only():
    assert normalize('  उ0  प्र0 ') == normalize('उ० प्र०')
    assert normalize('क्र0सं0') == normalize('क्र०सं०')
    assert normalize('10') != normalize('१०')
    assert normalize('ख05') != normalize('ख०5')
    assert normalize('100') == '100'
    assert normalize('1, 436') != normalize('1,436')


@pytest.mark.parametrize('answer,value,status', [
    (dict(status='printed', value='Rs. 12,34,567', quote='x'), 'Rs.  12,34,567', 'agreed'),
    (dict(status='printed', value='12,34,568', quote=''), '12,34,567', 'disagreed'),
    (dict(status='printed', value='abc', quote=''), 'ABC', 'disagreed'),
    (dict(status='handwriting', value='12', quote='12'), '12', 'unreadable'),
    (dict(status='seal', value='12', quote='12'), '12', 'unreadable'),
    (dict(status='logo', value='12', quote=''), '12', 'unreadable'),
    (dict(status='signature', value='12', quote=''), '12', 'unreadable'),
    (dict(status='printed', value='  ', quote=''), '12', 'unreadable'),
    (None, '12', 'unreadable'),
])
def test_only_exact_printed_answer_agrees(answer, value, status):
    got = judge(value, answer)
    assert got['status'] == status
    if answer and answer['status'] != 'printed':
        assert got['answer'] is None and got['quote'] is None


def test_parse_rejects_malformed_extra_and_conflicting_answers():
    row = lambda key, value: dict(id=key, status='printed', value=value, quote='')
    assert parse_answers('not json', ['q1']) == {}
    assert parse_answers('```json\n{"answers":[]}\n```', ['q1']) == {}
    text = json.dumps(dict(answers=[row('q1', 'a'), row('q1', 'b'), row('q2', 'c'), row('q3', 'd'),
                                    {**row('q2', 'e'), 'id': 'q4', 'note': 'x'}]))
    assert set(parse_answers(text, ['q1', 'q2'])) == {'q2'}


@pytest.mark.parametrize('value,text,confirmed', [
    ('12,34,567', 'Total 12,34,567 only', True),
    ('12', 'Total 12,34,567 only', False),
    ('34', 'Total 12,34,567', False),
    ('2026', 'Dated 01/07/2026', False),
    ('क', 'किताब', False),
    ('उ० प्र०', 'राज्य उ0  प्र0 में', True),
    ('999', 'Total 998', False),
])
def test_printed_text_check_needs_the_whole_value(value, text, confirmed):
    assert printed_text_confirms(value, text) is confirmed


@pytest.mark.parametrize('line,structured', [
    ('0.1.0a3', False), ('0.1.0a4', True), ('0.1.0a8', True), ('0.1.0', True), ('0.1.0.dev1', False), ('junk', False),
])
def test_askmill_release_gate(job, monkeypatch, line, structured):
    monkeypatch.setenv('STAND_IN_VERSION', line)
    assert askmill_support(job['runner'])['structured'] is structured


def test_old_askmill_fails_clearly_before_any_request(job, monkeypatch):
    monkeypatch.setenv('STAND_IN_VERSION', '0.1.0a3')
    with pytest.raises(ValueError, match='0.1.0a3 has no structured request v2'):
        check(job)
    assert calls(job) == [] and not job['output'].exists()


def test_plan_writes_nothing_and_reports_support(job, monkeypatch):
    monkeypatch.setenv('STAND_IN_VERSION', '0.1.0a3')
    got = plan_check(job['items'], job['output'], askmill=job['runner'])
    assert got['dry_run'] is True and got['model_called'] is False and got['pending'] == 2
    assert got['requests'] == 1 and got['max_tokens'] == token_limit(2)
    assert got['structured_requests'] is False and got['askmill_version'] == '0.1.0a3'
    assert calls(job) == [] and not job['output'].exists()


def test_plan_leaves_a_torn_result_line_alone(job):
    check(job)
    path = job['output'] / 'results.jsonl'
    lines = path.read_text().splitlines(True)
    torn = lines[0] + lines[1][:20]
    path.write_text(torn)
    got = plan_check(job['items'], job['output'], askmill=job['runner'])
    assert got['already_done'] == 1 and got['pending'] == 1 and path.read_text() == torn


def test_one_full_page_300dpi_schema_request_with_blind_values(job):
    before = job['pdf'].read_bytes()
    summary = check(job)
    assert summary['status'] == 'complete' and summary['counts'] == dict(agreed=1, disagreed=1, unreadable=0)
    sent = calls(job)
    assert len(sent) == 1 and sent[0]['batch']['schema_version'] == 'askmill.batch.v2'
    assert len(sent[0]['batch']['requests']) == 1
    request = sent[0]['batch']['requests'][0]
    assert request['schema_version'] == 'askmill.request.v2' and request['max_tokens'] == token_limit(2)
    schema = request['response_schema']['document']
    assert schema == response_schema(['q1', 'q2']) and request['response_schema']['sha256'] == schema_sha256(schema)
    answer = schema['properties']['answers']['items']
    assert set(answer['properties']) == {'id', 'status', 'value', 'quote'} and answer['additionalProperties'] is False
    assert sent[0]['args'][sent[0]['args'].index('--profile') + 1] == 'vision-review'
    assert '--lease' not in sent[0]['args']
    assert '"field":"state","kind":"text"' in request['prompt'] and 'What is the total?' in request['prompt']
    wire = json.dumps(request, ensure_ascii=False)
    assert '998' not in wire and 'प्र०' not in wire
    assert len(request['images']) == 1
    with Image.open(request['images'][0]) as image:
        assert image.size == (math.ceil(200 * 300 / 72), math.ceil(300 * 300 / 72))
    got = results(job)
    assert got['a']['status'] == 'agreed' and got['b']['status'] == 'disagreed' and got['b']['stays_flagged'] is True
    assert got['b']['current_value'] == '998' and got['b']['answer'] == '999' and got['b']['quote'] == 'Total 999'
    assert got['a']['receipt_id'] and got['a']['dpi'] == 300 and got['a']['value_changed'] is False
    assert got['a']['source_reported'] == 'printed'
    assert job['pdf'].read_bytes() == before
    assert list((job['output'] / 'receipts').glob('*/stdout.json'))


def test_request_does_not_depend_on_the_hidden_value():
    item = dict(field='total', kind='amount', question=None)
    assert request_for([dict(item, value='1')], 'p.png', 60) == request_for([dict(item, value='9' * 150)], 'p.png', 60)


def test_agreement_on_a_scan_stays_review_only(job):
    summary = check(job)
    row = results(job)['a']
    assert row['page_kind'] == 'scanned' and row['status'] == 'agreed'
    assert row['review_only'] is True and row['printed_source_verified'] is False and row['stays_flagged'] is True
    assert summary['agreed_confirmed'] == 0 and summary['agreed_review_only'] == 1 and summary['still_flagged'] == 2


def layered_job(job, monkeypatch, render_mode, raster):
    pymupdf = pytest.importorskip('pymupdf')
    document = pymupdf.open()
    page = document.new_page(width=300, height=400)
    if raster:
        buffer = job['pdf'].with_name('page.png')
        Image.new('RGB', (300, 400), 'white').save(buffer)
        page.insert_image(page.rect, filename=str(buffer))
    page.insert_text((30, 60), 'Total amount 12,34,567 payable under this order by the respondent', fontsize=8,
                      render_mode=render_mode)
    pdf = job['pdf'].with_name('layered.pdf')
    document.save(pdf)
    job['items'].write_text(json.dumps(dict(id='x', pdf=str(pdf), page=1, field='total', kind='amount',
                                            value='12,34,567')) + '\n')
    monkeypatch.setenv('STAND_IN_ANSWERS', json.dumps([dict(id='q1', status='printed', value='12,34,567',
                                                            quote='Total amount 12,34,567')]))


def test_visible_text_confirms_an_agreement(job, monkeypatch):
    layered_job(job, monkeypatch, 0, False)
    summary = check(job)
    row = results(job)['x']
    assert row['page_kind'] == 'digital' and row['printed_source_verified'] is True
    assert row['review_only'] is False and row['stays_flagged'] is False and summary['still_flagged'] == 0


@pytest.mark.parametrize('render_mode', [0, 3])
def test_text_on_a_page_covering_raster_never_confirms_an_agreement(job, monkeypatch, render_mode):
    layered_job(job, monkeypatch, render_mode, True)
    check(job)
    row = results(job)['x']
    assert row['page_kind'] == 'scanned' and row['status'] == 'agreed'
    assert row['printed_source_verified'] is False and row['review_only'] is True and row['stays_flagged'] is True


def test_schema_invalid_page_is_unreadable_and_keeps_no_answer(job, monkeypatch):
    monkeypatch.setenv('STAND_IN_MODE', 'schema_invalid')
    summary = check(job)
    assert summary['counts'] == dict(agreed=0, disagreed=0, unreadable=2)
    assert all(r['reason'] == 'schema_invalid' and r['answer'] is None for r in results(job).values())


def test_too_many_items_on_a_page_are_refused(job):
    rows = [dict(id=str(n), pdf=str(job['pdf']), page=1, field=f'f{n}', value='1') for n in range(MAX_ITEMS_PER_PAGE + 1)]
    job['items'].write_text(''.join(json.dumps(r) + '\n' for r in rows))
    with pytest.raises(ValueError, match='items on one page'):
        check(job)
    assert calls(job) == []


def test_resume_by_item_sends_only_new_items(job):
    check(job)
    rows = job['items'].read_text()
    extra = dict(id='c', pdf=str(job['pdf']), page=2, field='date', value='01 Jul 2026')
    job['items'].write_text(rows + json.dumps(extra) + '\n')
    summary = check(job)
    sent = calls(job)
    assert len(sent) == 2 and 'date' in sent[1]['batch']['requests'][0]['prompt']
    assert 'state' not in sent[1]['batch']['requests'][0]['prompt']
    assert summary['already_done'] == 2 and len(results(job)) == 3
    check(job)
    assert len(calls(job)) == 2


def test_torn_last_result_line_is_rerun(job):
    check(job)
    path = job['output'] / 'results.jsonl'
    lines = path.read_text().splitlines(True)
    path.write_text(lines[0] + lines[1][:20])
    check(job)
    assert len(calls(job)) == 2 and set(results(job)) == {'a', 'b'}


def test_busy_lease_stops_without_recording_results(job, monkeypatch):
    monkeypatch.setenv('STAND_IN_MODE', 'busy')
    summary = check(job)
    assert summary['status'] == 'stopped' and summary['runner_status'] == 'busy' and summary['pending'] == 2
    assert summary['still_flagged'] == 2
    assert not (job['output'] / 'results.jsonl').exists() or not results(job)
    monkeypatch.delenv('STAND_IN_MODE')
    assert check(job)['status'] == 'complete'


def test_incomplete_response_stays_flagged_as_unreadable(job, monkeypatch):
    monkeypatch.setenv('STAND_IN_MODE', 'incomplete')
    summary = check(job)
    assert summary['counts']['unreadable'] == 2 and summary['counts']['agreed'] == 0
    assert all(r['stays_flagged'] for r in results(job).values())


def test_changed_pdf_is_refused_after_results(job):
    check(job)
    job['pdf'].write_bytes(make_pdf(job['pdf'].with_name('b.pdf'), pages=3).read_bytes())
    summary = check(job)
    assert summary['already_done'] == 0 and len(calls(job)) == 2


@pytest.mark.parametrize('row,message', [
    (dict(page=1, field='x', question='y', value='1'), 'exactly one'),
    (dict(page=1, field='x', value='  '), 'value'),
    (dict(page=0, field='x', value='1'), 'page'),
    (dict(page=9, field='x', value='1'), 'outside'),
])
def test_bad_items_are_refused_before_any_model_call(job, row, message):
    job['items'].write_text(json.dumps(dict(pdf=str(job['pdf']), **row)) + '\n')
    with pytest.raises(ValueError, match=message):
        check(job)
    assert calls(job) == []


def test_cli_command(job, capsys):
    code = main(['page-check', '--input', str(job['items']), '--output', str(job['output']),
                 '--askmill', str(job['runner']), '--json'])
    assert code == 0 and json.loads(capsys.readouterr().out)['counts']['agreed'] == 1


def test_cli_plan_calls_no_model(job, capsys):
    code = main(['page-check', '--input', str(job['items']), '--output', str(job['output']),
                 '--askmill', str(job['runner']), '--plan', '--json'])
    assert code == 0 and json.loads(capsys.readouterr().out)['model_called'] is False and calls(job) == []
