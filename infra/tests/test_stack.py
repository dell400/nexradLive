import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from nexrad_infra.stack import NexradStack

ENV = cdk.Environment(account="194722431875", region="us-east-1")


def synth(**ctx):
    context = {"alert_email": "test@example.com", **ctx}
    app = cdk.App(context=context)
    return Template.from_stack(NexradStack(app, "Nexrad", env=ENV))


@pytest.fixture(scope="module")
def t():
    return synth(peregrine_principal_arn="arn:aws:iam::111111111111:root", peregrine_external_id="x")


def test_spot_persistent_stop(t):
    t.has_resource_properties("AWS::EC2::LaunchTemplate", {"LaunchTemplateData": Match.object_like({
        "InstanceType": "m7i.xlarge",
        "InstanceMarketOptions": {"MarketType": "spot", "SpotOptions": Match.object_like(
            {"SpotInstanceType": "persistent", "InstanceInterruptionBehavior": "stop"})}})})


def test_root_volume_50gb_gp3(t):
    t.has_resource_properties("AWS::EC2::LaunchTemplate", {"LaunchTemplateData": Match.object_like({
        "BlockDeviceMappings": [Match.object_like({"Ebs": Match.object_like({"VolumeSize": 50, "VolumeType": "gp3"})})]})})


def test_no_ingress(t):
    for sg in t.find_resources("AWS::EC2::SecurityGroup").values():
        assert not sg["Properties"].get("SecurityGroupIngress")


def test_github_trust_main_only(t):
    assert "repo:dell400/nexradLive:ref:refs/heads/main" in json.dumps(t.find_resources("AWS::IAM::Role"))


def test_peregrine_read_is_prefix_limited(t):
    pol = json.dumps(t.find_resources("AWS::IAM::Policy"))
    assert "v=1/exports/peregrine/*" in pol
    assert "sts:ExternalId" in json.dumps(t.find_resources("AWS::IAM::Role"))


def test_peregrine_user_mode_creates_user_without_keys():
    tu = synth(peregrine_mode="user")
    tu.resource_count_is("AWS::IAM::User", 1)
    tu.resource_count_is("AWS::IAM::AccessKey", 0)


def test_no_nat_and_no_access_keys(t):
    t.resource_count_is("AWS::EC2::NatGateway", 0)
    t.resource_count_is("AWS::IAM::AccessKey", 0)


def test_bucket_private_and_retained(t):
    t.has_resource("AWS::S3::Bucket", {"DeletionPolicy": "Retain", "Properties": Match.object_like({
        "PublicAccessBlockConfiguration": {"BlockPublicAcls": True, "BlockPublicPolicy": True,
                                           "IgnorePublicAcls": True, "RestrictPublicBuckets": True}})})


def test_alarms_and_schedules(t):
    t.resource_count_is("AWS::CloudWatch::Alarm", 3)
    t.resource_count_is("AWS::Scheduler::Schedule", 4)
    t.has_resource_properties("AWS::CloudWatch::Alarm", {"MetricName": "Heartbeat", "TreatMissingData": "breaching"})


def test_alert_email_subscription(t):
    t.has_resource_properties("AWS::SNS::Subscription", {"Protocol": "email", "Endpoint": "test@example.com"})


def test_log_group_30_days(t):
    t.has_resource_properties("AWS::Logs::LogGroup", {"LogGroupName": "/nexrad/worker", "RetentionInDays": 30})
