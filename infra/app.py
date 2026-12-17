#!/usr/bin/env python3
import aws_cdk as cdk

from nexrad_infra.stack import NexradStack

app = cdk.App()
NexradStack(app, "Nexrad", env=cdk.Environment(account="194722431875", region="us-east-1"))
app.synth()
