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


def test_one_spot_instance_via_asg_not_a_bare_instance(t):
    t.resource_count_is("AWS::EC2::Instance", 0)
    t.has_resource_properties("AWS::AutoScaling::AutoScalingGroup", {
        "MinSize": "1", "MaxSize": "1",
        "MixedInstancesPolicy": Match.object_like({
            "InstancesDistribution": Match.object_like({
                "OnDemandPercentageAboveBaseCapacity": 0, "SpotAllocationStrategy": "price-capacity-optimized"}),
            # AMD 7th gen only: 1 physical core per vCPU. Intel/older AMD xlarge = 2 hyperthreaded cores,
            # which measured 17 s/scan/worker vs the 4 workers' needs (runbook section 7).
            "LaunchTemplate": Match.object_like({"Overrides": [
                {"InstanceType": "m7a.xlarge"}, {"InstanceType": "r7a.xlarge"}]})})})
    asg = next(iter(t.find_resources("AWS::AutoScaling::AutoScalingGroup").values()))
    assert asg["UpdatePolicy"]["AutoScalingRollingUpdate"]["MaxBatchSize"] == 1
    lt = next(iter(t.find_resources("AWS::EC2::LaunchTemplate").values()))["Properties"]["LaunchTemplateData"]
    assert "InstanceMarketOptions" not in lt          # the ASG owns spot, so nothing outlives a replacement
    assert lt["MetadataOptions"]["HttpPutResponseHopLimit"] == 2   # containers can reach IMDSv2


def test_season_scaling_and_alarm_schedules(t):
    t.resource_count_is("AWS::AutoScaling::ScheduledAction", 2)
    t.has_resource_properties("AWS::AutoScaling::ScheduledAction", {
        "Recurrence": "0 12 16 6,11 *", "TimeZone": "America/New_York", "MinSize": 0, "MaxSize": 0, "DesiredCapacity": 0})
    t.has_resource_properties("AWS::AutoScaling::ScheduledAction", {
        "Recurrence": "0 12 1 3,8 *", "MinSize": 1, "MaxSize": 1, "DesiredCapacity": 1})
    t.resource_count_is("AWS::Scheduler::Schedule", 2)


def test_every_alarm_watches_the_live_service(t):
    alarms = t.find_resources("AWS::CloudWatch::Alarm").values()
    assert len(alarms) == 3
    for a in alarms:
        assert a["Properties"]["Dimensions"] == [{"Name": "Service", "Value": "live"}]


def test_github_ssm_is_scoped_by_tag(t):
    pol = json.dumps(t.find_resources("AWS::IAM::Policy"))
    assert "ssm:resourceTag/Name" in pol and "nexrad-worker" in pol
    assert "ec2:DescribeInstances" in pol          # the build workflow finds the instance by its Name tag


def test_user_data_skips_stray_files(tmp_path, monkeypatch):
    import nexrad_infra.stack as stack
    for f in stack.HOST_DIR.iterdir():
        (tmp_path / f.name).write_bytes(f.read_bytes())
    (tmp_path / ".DS_Store").write_bytes(b"\x00\x01Bud1")
    monkeypatch.setattr(stack, "HOST_DIR", tmp_path)
    assert ".DS_Store" not in json.dumps(synth().find_resources("AWS::EC2::LaunchTemplate"))


def test_root_volume_50gb_gp3(t):
    t.has_resource_properties("AWS::EC2::LaunchTemplate", {"LaunchTemplateData": Match.object_like({
        "BlockDeviceMappings": [Match.object_like({"Ebs": Match.object_like({"VolumeSize": 50, "VolumeType": "gp3"})})]})})


def test_no_ingress(t):
    for sg in t.find_resources("AWS::EC2::SecurityGroup").values():
        assert not sg["Properties"].get("SecurityGroupIngress")


def test_github_trust_main_only(t):
    roles = json.dumps(t.find_resources("AWS::IAM::Role"))
    assert "repo:dell400/nexradLive:ref:refs/heads/main" in roles
    # GitHub's immutable subject format (this repo uses it): owner and repo carry their numeric IDs
    assert "repo:dell400@329626657/nexradLive@1470351635:ref:refs/heads/main" in roles
    assert "refs/heads/*" not in roles and ":*" not in roles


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


def test_heartbeat_alarm_breaches_on_missing_data(t):
    t.has_resource_properties("AWS::CloudWatch::Alarm", {"MetricName": "Heartbeat", "TreatMissingData": "breaching"})


def test_alert_email_subscription(t):
    t.has_resource_properties("AWS::SNS::Subscription", {"Protocol": "email", "Endpoint": "test@example.com"})


def test_log_group_30_days(t):
    t.has_resource_properties("AWS::Logs::LogGroup", {"LogGroupName": "/nexrad/worker", "RetentionInDays": 30})


def _asgs(t):
    return {a["Properties"].get("AutoScalingGroupName", "live"): a for a in
            t.find_resources("AWS::AutoScaling::AutoScalingGroup").values()}


def _user_data_text(t, size: str) -> str:
    for lt in t.find_resources("AWS::EC2::LaunchTemplate").values():
        data = lt["Properties"]["LaunchTemplateData"]
        if data["InstanceType"] == f"m7a.{size}":
            return json.dumps(data["UserData"])
    raise AssertionError(f"no m7a.{size} launch template")


def test_backfill_server_is_separate_16_core_and_off_by_default(t):
    asgs = _asgs(t)
    assert set(asgs) == {"live", "nexrad-backfill"}
    b = asgs["nexrad-backfill"]["Properties"]
    assert (b["MinSize"], b["MaxSize"]) == ("0", "1") and "DesiredCapacity" not in b   # deploys never start it
    assert [o["InstanceType"] for o in b["MixedInstancesPolicy"]["LaunchTemplate"]["Overrides"]] == \
        ["m7a.4xlarge", "r7a.4xlarge"]
    assert [o["InstanceType"] for o in asgs["live"]["Properties"]["MixedInstancesPolicy"]["LaunchTemplate"]["Overrides"]] == \
        ["m7a.xlarge", "r7a.xlarge"]


def test_each_server_knows_its_role_and_size(t):
    live, back = _user_data_text(t, "xlarge"), _user_data_text(t, "4xlarge")
    assert "NEXRAD_ROLE=live" in live and "NEXRAD_ROLE=backfill" in back
    assert "BACKFILL_WORKERS=16" in back and "VOL2BIRD_SLOTS=20" in back
    assert "ALERT_TOPIC_ARN" in back and "BACKFILL_ASG=nexrad-backfill" in back


def test_backfill_server_can_stop_itself_and_send_email(t):
    pol = json.dumps(t.find_resources("AWS::IAM::Policy"))
    assert "autoscaling:SetDesiredCapacity" in pol and "autoScalingGroupName/nexrad-backfill" in pol
    assert "sns:Publish" in pol


def test_github_ops_can_queue_jobs_start_backfill_and_read_status(t):
    gh = [p for p in t.find_resources("AWS::IAM::Policy").values()
          if "GithubRole" in json.dumps(p["Properties"]["Roles"])]
    pol = json.dumps(gh)
    for action in ("s3:PutObject", "s3:DeleteObject", "logs:FilterLogEvents", "autoscaling:SetDesiredCapacity",
                   "autoscaling:DescribeAutoScalingGroups"):
        assert action in pol, action
    assert "jobs/*" in pol and "v=1/validation/*" in pol
