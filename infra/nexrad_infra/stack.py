"""The one stack for the v1 NEXRAD pipeline (see docs/superpowers/specs/2026-12-17-nexrad-v1-design.md)."""
from __future__ import annotations

from pathlib import Path

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack, Tags
from aws_cdk import aws_autoscaling as autoscaling
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subs
from constructs import Construct

HOST_DIR = Path(__file__).resolve().parent / "host"
EXPORT_PREFIX = "v=1/exports/peregrine/"
# 4 physical cores each (AMD 7th gen has no SMT). vol2bird is CPU-bound: an Intel xlarge is only 2 cores
# with hyperthreading and benched at 838 scans/h with 4 workers. r7a is the same CPUs with more memory.
INSTANCE_TYPES = ["m7a.xlarge", "r7a.xlarge"]
HOST_SUFFIXES = (".service", ".timer", ".sh")
NAME_TAG = "nexrad-worker"
TZ = "America/New_York"


class NexradStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        ctx = self.node.try_get_context
        alert_email = ctx("alert_email")
        if not alert_email:
            raise ValueError("pass -c alert_email=<address>")
        github_repo = ctx("github_repo") or "dell400/nexradLive"
        # GitHub's immutable OIDC subject carries numeric IDs: repo:<owner>@<owner_id>/<repo>@<repo_id>
        # (`gh api repos/<owner>/<repo>/actions/oidc/customization/sub` shows the prefix in use).
        github_repo_ids = ctx("github_repo_ids") or "dell400@329626657/nexradLive@1470351635"

        # ---- storage -------------------------------------------------------
        bucket = s3.Bucket(self, "Data", block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                           encryption=s3.BucketEncryption.S3_MANAGED, enforce_ssl=True,
                           removal_policy=RemovalPolicy.RETAIN)
        repo = ecr.Repository(self, "Repo", repository_name="nexrad-worker", removal_policy=RemovalPolicy.RETAIN,
                              lifecycle_rules=[ecr.LifecycleRule(max_image_count=10)])
        log_group = logs.LogGroup(self, "Logs", log_group_name="/nexrad/worker",
                                  retention=logs.RetentionDays.ONE_MONTH, removal_policy=RemovalPolicy.DESTROY)

        # ---- server --------------------------------------------------------
        vpc = ec2.Vpc.from_lookup(self, "Vpc", is_default=True)
        sg = ec2.SecurityGroup(self, "Sg", vpc=vpc, allow_all_outbound=True,
                               description="NEXRAD worker: no inbound; SSM for access")
        role = iam.Role(self, "InstanceRole", assumed_by=iam.ServicePrincipal("ec2.amazonaws.com"),
                        managed_policies=[iam.ManagedPolicy.from_aws_managed_policy_name(
                            "AmazonSSMManagedInstanceCore")])
        bucket.grant_read_write(role)
        repo.grant_pull(role)
        log_group.grant_write(role)
        role.add_to_policy(iam.PolicyStatement(actions=["cloudwatch:PutMetricData"], resources=["*"],
                                               conditions={"StringEquals": {"cloudwatch:namespace": "Nexrad"}}))

        lt = ec2.LaunchTemplate(
            self, "Lt",
            instance_type=ec2.InstanceType(INSTANCE_TYPES[0]),
            machine_image=ec2.MachineImage.latest_amazon_linux2023(cpu_type=ec2.AmazonLinuxCpuType.X86_64),
            role=role,
            security_group=sg,
            user_data=self._user_data(bucket.bucket_name, repo.repository_uri),
            block_devices=[ec2.BlockDevice(device_name="/dev/xvda", volume=ec2.BlockDeviceVolume.ebs(
                50, volume_type=ec2.EbsDeviceVolumeType.GP3, encrypted=True))],
            require_imdsv2=True,
            http_put_response_hop_limit=2,  # containers on the docker bridge need the extra hop for IMDSv2
        )
        # One spot instance, owned by an ASG: an interruption or a launch-template change replaces the
        # instance cleanly (no orphaned persistent spot requests). All state that matters is in S3.
        asg = autoscaling.AutoScalingGroup(
            self, "Asg", vpc=vpc, vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            min_capacity=1, max_capacity=1,
            mixed_instances_policy=autoscaling.MixedInstancesPolicy(
                launch_template=lt,
                launch_template_overrides=[autoscaling.LaunchTemplateOverrides(instance_type=ec2.InstanceType(t))
                                           for t in INSTANCE_TYPES],
                instances_distribution=autoscaling.InstancesDistribution(
                    on_demand_base_capacity=0, on_demand_percentage_above_base_capacity=0,
                    spot_allocation_strategy=autoscaling.SpotAllocationStrategy.PRICE_CAPACITY_OPTIMIZED)),
            update_policy=autoscaling.UpdatePolicy.rolling_update(max_batch_size=1, min_instances_in_service=0),
        )
        Tags.of(asg).add("Name", NAME_TAG)

        # ---- alerts --------------------------------------------------------
        topic = sns.Topic(self, "Alerts", display_name="NEXRAD pipeline alerts")
        topic.add_subscription(subs.EmailSubscription(alert_email))

        def metric(name: str, stat: str, minutes: int) -> cw.Metric:
            return cw.Metric(namespace="Nexrad", metric_name=name, statistic=stat, period=Duration.minutes(minutes),
                             dimensions_map={"Service": "live"})  # a backfill's beats must not mask a dead live loop

        alarms = [
            cw.Alarm(self, "HeartbeatMissing", alarm_name="nexrad-heartbeat-missing",
                     alarm_description="No worker heartbeat for 30 minutes",
                     metric=metric("Heartbeat", "SampleCount", 30), threshold=1, evaluation_periods=1,
                     comparison_operator=cw.ComparisonOperator.LESS_THAN_THRESHOLD,
                     treat_missing_data=cw.TreatMissingData.BREACHING),
            cw.Alarm(self, "Stalled", alarm_name="nexrad-stalled",
                     alarm_description="Stations are in a migration night but no scan has succeeded for 60 minutes",
                     metric=metric("Stalled", "Maximum", 5), threshold=1, evaluation_periods=2,
                     comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                     treat_missing_data=cw.TreatMissingData.NOT_BREACHING),
            cw.Alarm(self, "ExportTooLarge", alarm_name="nexrad-export-too-large",
                     alarm_description="Peregrine export reached 95,000 rows (cap is 100,000)",
                     metric=metric("ExportRows", "Maximum", 5), threshold=95_000, evaluation_periods=1,
                     comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                     treat_missing_data=cw.TreatMissingData.NOT_BREACHING),
        ]
        for a in alarms:
            a.add_alarm_action(cw_actions.SnsAction(topic))

        # ---- seasons: no server between seasons; alarms quiet while it is off ----
        asg.scale_on_schedule("StopAfterSeason", schedule=autoscaling.Schedule.expression("0 12 16 6,11 *"),
                              time_zone=TZ, min_capacity=0, max_capacity=0, desired_capacity=0)
        asg.scale_on_schedule("StartBeforeSeason", schedule=autoscaling.Schedule.expression("0 12 1 3,8 *"),
                              time_zone=TZ, min_capacity=1, max_capacity=1, desired_capacity=1)
        alarm_names = [a.alarm_name for a in alarms]
        self._schedule("DisableAlarmsAfterSeason", "cron(0 12 16 6,11 ? *)", "cloudwatch:disableAlarmActions",
                       {"AlarmNames": alarm_names}, ["cloudwatch:DisableAlarmActions"], [a.alarm_arn for a in alarms])
        self._schedule("EnableAlarmsBeforeSeason", "cron(0 13 1 3,8 ? *)", "cloudwatch:enableAlarmActions",
                       {"AlarmNames": alarm_names}, ["cloudwatch:EnableAlarmActions"], [a.alarm_arn for a in alarms])

        # ---- GitHub Actions (OIDC): push images, restart the worker ---------
        oidc = iam.OidcProviderNative(self, "GithubOidc", url="https://token.actions.githubusercontent.com",
                                      client_ids=["sts.amazonaws.com"])
        gh_role = iam.Role(self, "GithubRole", assumed_by=iam.WebIdentityPrincipal(
            oidc.oidc_provider_arn, conditions={"StringEquals": {
                "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                "token.actions.githubusercontent.com:sub": [f"repo:{github_repo}:ref:refs/heads/main",
                                                            f"repo:{github_repo_ids}:ref:refs/heads/main"]}}))
        repo.grant_pull_push(gh_role)
        gh_role.add_to_policy(iam.PolicyStatement(
            actions=["ssm:SendCommand"], resources=[self.format_arn(service="ec2", resource="instance", resource_name="*")],
            conditions={"StringEquals": {"ssm:resourceTag/Name": NAME_TAG}}))
        gh_role.add_to_policy(iam.PolicyStatement(actions=["ssm:SendCommand"], resources=[
            f"arn:aws:ssm:{self.region}::document/AWS-RunShellScript"]))
        gh_role.add_to_policy(iam.PolicyStatement(
            actions=["ssm:GetCommandInvocation", "ssm:ListCommandInvocations", "ec2:DescribeInstances"],
            resources=["*"]))

        # ---- Peregrine read access (export prefix only) ----------------------
        read_export = [
            iam.PolicyStatement(actions=["s3:GetObject"], resources=[bucket.arn_for_objects(EXPORT_PREFIX + "*")]),
            iam.PolicyStatement(actions=["s3:ListBucket"], resources=[bucket.bucket_arn],
                                conditions={"StringLike": {"s3:prefix": [EXPORT_PREFIX + "*"]}}),
        ]
        if ctx("peregrine_principal_arn"):
            if not ctx("peregrine_external_id"):
                raise ValueError("peregrine_principal_arn needs peregrine_external_id")
            pg = iam.Role(self, "PeregrineRole", assumed_by=iam.ArnPrincipal(ctx("peregrine_principal_arn")),
                          external_ids=[ctx("peregrine_external_id")], description="Peregrine reads the nightly export")
            for st in read_export:
                pg.add_to_policy(st)
            CfnOutput(self, "PeregrineRoleArn", value=pg.role_arn)
        elif ctx("peregrine_mode") == "user":
            user = iam.User(self, "PeregrineUser")
            for st in read_export:
                user.add_to_policy(st)
            CfnOutput(self, "PeregrineUserName", value=user.user_name)

        CfnOutput(self, "BucketName", value=bucket.bucket_name)
        CfnOutput(self, "EcrRepositoryUri", value=repo.repository_uri)
        CfnOutput(self, "AutoScalingGroupName", value=asg.auto_scaling_group_name)
        CfnOutput(self, "GithubRoleArn", value=gh_role.role_arn)
        CfnOutput(self, "AlertTopicArn", value=topic.topic_arn)
        CfnOutput(self, "ExportUri", value=f"s3://{bucket.bucket_name}/{EXPORT_PREFIX}nightly.csv")

    def _user_data(self, bucket_name: str, ecr_uri: str) -> ec2.UserData:
        ud = ec2.UserData.for_linux()
        ud.add_commands("mkdir -p /opt/nexrad",
                        f"printf 'NEXRAD_BUCKET=%s\\nECR_URI=%s\\nAWS_REGION=us-east-1\\n' '{bucket_name}' '{ecr_uri}'"
                        " > /etc/nexrad.env")
        for f in sorted(p for p in HOST_DIR.iterdir() if p.suffix in HOST_SUFFIXES):
            ud.add_commands(f"cat > '/opt/nexrad/{f.name}' <<'NEXRAD_EOF'\n{f.read_text()}NEXRAD_EOF")
        ud.add_commands("sh /opt/nexrad/bootstrap.sh")
        return ud

    def _schedule(self, cid: str, cron: str, api: str, payload: dict, actions: list[str], resources: list[str]):
        role = iam.Role(self, f"{cid}Role", assumed_by=iam.ServicePrincipal("scheduler.amazonaws.com"))
        role.add_to_policy(iam.PolicyStatement(actions=actions, resources=resources))
        return scheduler.CfnSchedule(
            self, cid,
            schedule_expression=cron,
            schedule_expression_timezone=TZ,
            flexible_time_window=scheduler.CfnSchedule.FlexibleTimeWindowProperty(mode="OFF"),
            target=scheduler.CfnSchedule.TargetProperty(
                arn=f"arn:aws:scheduler:::aws-sdk:{api}", role_arn=role.role_arn,
                input=self.to_json_string(payload)),
        )
