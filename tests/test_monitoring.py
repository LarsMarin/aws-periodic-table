"""Log retention and the alarm when the monthly run did not happen at all."""
import os
from datetime import datetime, timedelta, timezone

import pytest
import yaml

TEMPLATE = os.path.join(os.path.dirname(__file__), '..', 'infrastructure', 'template.yaml')


class _CfnLoader(yaml.SafeLoader):
    pass


# Keep CloudFormation short forms (!Ref, !Sub, ...) as plain values
_CfnLoader.add_multi_constructor('!', lambda loader, suffix, node: (
    loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode)
    else loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode)
    else loader.construct_mapping(node)))


@pytest.fixture(scope='module')
def resources():
    with open(TEMPLATE, encoding='utf-8') as f:
        return yaml.load(f, Loader=_CfnLoader)['Resources']


class FakeS3:
    def __init__(self, last_modified):
        self.last_modified = last_modified

    def head_object(self, Bucket, Key):
        return {'LastModified': self.last_modified}


NOW = datetime(2027, 1, 2, 6, 0, tzinfo=timezone.utc)


def test_fresh_page_passes():
    import lambda_handler as L
    L.check_freshness(FakeS3(NOW - timedelta(hours=30)), 'b', 'index.html', now=NOW)


def test_stale_page_fails_the_run_so_the_error_alarm_mails():
    import lambda_handler as L
    with pytest.raises(RuntimeError, match='index.html'):
        L.check_freshness(FakeS3(NOW - timedelta(days=32)), 'b', 'index.html', now=NOW)


def test_check_event_does_not_regenerate(monkeypatch):
    import lambda_handler as L
    calls = []
    monkeypatch.setattr(L, 'check_freshness', lambda *a, **k: calls.append(a))
    monkeypatch.setattr(L, 'get_data_from_directory', lambda: pytest.fail('check must not regenerate'))
    L.lambda_handler({'check': 'freshness'}, None)
    assert len(calls) == 1


def test_log_group_has_retention(resources):
    group = next(r for r in resources.values() if r['Type'] == 'AWS::Logs::LogGroup')
    assert group['Properties']['RetentionInDays'] > 0
    fn = resources['ProductScraper']['Properties']
    assert 'LoggingConfig' in fn and 'LogGroup' in fn['LoggingConfig']


def test_freshness_check_scheduled_after_monthly_run(resources):
    rule = resources['ProductScraperFreshnessCheck']['Properties']
    assert rule['ScheduleExpression'] == 'cron(0 6 2 * ? *)'  # 30 h after cron(0 0 1 * ? *)
    assert '"check": "freshness"' in rule['Targets'][0]['Input']
    assert any(r['Type'] == 'AWS::Lambda::Permission'
               and r['Properties']['SourceArn'] == ['ProductScraperFreshnessCheck', 'Arn']
               for r in resources.values())
