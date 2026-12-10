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


CF_TEMPLATE = os.path.join(os.path.dirname(__file__), '..', 'infrastructure', 'cloudfront.yaml')


@pytest.fixture(scope='module')
def cf_resources():
    with open(CF_TEMPLATE, encoding='utf-8') as f:
        return yaml.load(f, Loader=_CfnLoader)['Resources']


def test_access_log_bucket_deletes_logs_after_30_days(resources):
    bucket = resources['AccessLogBucket']
    assert bucket['Condition'] == 'HasCloudFront'
    props = bucket['Properties']
    rule = props['LifecycleConfiguration']['Rules'][0]
    assert rule['Status'] == 'Enabled' and rule['ExpirationInDays'] == 30
    assert all(props['PublicAccessBlockConfiguration'].values())


def test_only_cloudfront_log_delivery_may_write_the_log_bucket(resources):
    allow = [s for s in resources['AccessLogBucketPolicy']['Properties']['PolicyDocument']['Statement']
             if s['Effect'] == 'Allow']
    assert len(allow) == 1
    assert allow[0]['Principal'] == {'Service': 'delivery.logs.amazonaws.com'}
    assert allow[0]['Action'] == 's3:PutObject'
    assert 'delivery-source' in str(allow[0]['Condition']['ArnLike']['aws:SourceArn'])


def test_access_logs_store_client_ip_but_nothing_more(cf_resources):
    fields = cf_resources['AccessLogDelivery']['Properties']['RecordFields']
    assert not {'x-forwarded-for', 'c-port', 'cs(Cookie)'} & set(fields)
    assert {'timestamp', 'c-ip', 'cs-uri-stem', 'sc-status', 'cs(Referer)', 'c-country'} <= set(fields)
    assert cf_resources['AccessLogSource']['Properties']['LogType'] == 'ACCESS_LOGS'


def test_waf_blocks_every_path_the_site_does_not_serve(cf_resources):
    import re
    acl = cf_resources['WebACL']['Properties']
    assert acl['Scope'] == 'CLOUDFRONT' and 'Allow' in acl['DefaultAction']
    rule = next(r for r in acl['Rules'] if r['Name'] == 'OnlyServedPaths')
    assert 'Block' in rule['Action']
    match = rule['Statement']['NotStatement']['Statement']['RegexMatchStatement']
    assert 'UriPath' in match['FieldToMatch']
    served = re.compile(match['RegexString'])
    # every file the Lambda may write (IAM PutObject in template.yaml) must stay reachable
    for path in ['/', '/index.html', '/index_directory.html', '/index_esc.html', '/index_scrape.html',
                 '/manifest.json', '/sw.js', '/icon-192.png', '/icon-512.png', '/history.html']:
        assert served.search(path), path
    for path in ['/.env', '/.git/config', '/login', '/wp-login.php', '/index.php', '/api/auth/session',
                 '/index.html/../.env', '/sw.js.bak', '/history.json']:  # history.json: the Lambda's state
        assert not served.search(path), path
    dist = cf_resources['CloudFrontDistribution']['Properties']['DistributionConfig']
    assert dist['WebACLId'] == 'WebACL.Arn'


def test_unknown_paths_show_the_table_but_keep_their_error_status(cf_resources):
    # people who mistype a path see the table; crawlers and scanners still get a 404 (no soft 404),
    # and access_log_stats still recognizes scanners by their 4xx
    errors = cf_resources['CloudFrontDistribution']['Properties']['DistributionConfig']['CustomErrorResponses']
    by_code = {e['ErrorCode']: e for e in errors}
    assert set(by_code) == {403, 404}  # S3 via OAC and the WAF rule OnlyServedPaths answer 403
    for e in by_code.values():
        assert e['ResponsePagePath'] == '/${ObjectKey}' and e['ResponseCode'] == 404


def _statements(resources):
    """Policy statements of the Lambda role; !If conditions resolved to their 'true' branch."""
    role = next(r for r in resources.values() if r['Type'] == 'AWS::IAM::Role'
                and 'lambda.amazonaws.com' in str(r['Properties']['AssumeRolePolicyDocument']))
    out = []
    for st in role['Properties']['Policies'][0]['PolicyDocument']['Statement']:
        st = st[1] if isinstance(st, list) else st
        out.append(st)
    return out


def _resources_for(statements, action):
    res = []
    for st in statements:
        acts = st['Action'] if isinstance(st['Action'], list) else [st['Action']]
        if action in acts:
            res += st['Resource'] if isinstance(st['Resource'], list) else [st['Resource']]
    return res


def test_lambda_may_keep_its_history_state_and_nothing_more(resources):
    sts = _statements(resources)
    assert {'arn:aws:s3:::${Bucket}/history.html', 'arn:aws:s3:::${Bucket}/history.json'} <= set(
        _resources_for(sts, 's3:PutObject'))
    assert set(_resources_for(sts, 's3:GetObject')) == {'arn:aws:s3:::${Bucket}/${Key}',
                                                        'arn:aws:s3:::${Bucket}/history.json'}
    # ListBucket so a missing history.json reads as NoSuchKey (first run) instead of AccessDenied. No s3:prefix
    # condition: GetObject's implicit ListBucket check carries no prefix, so the condition would never match
    (listing,) = [st for st in sts if 's3:ListBucket' in str(st['Action'])]
    assert listing['Resource'] == 'arn:aws:s3:::${Bucket}' and 'Condition' not in listing
