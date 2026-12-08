#!/usr/bin/env python3
import os

import aws_cdk as cdk

from stacks.aiorg_stack import AIOrgStack


app = cdk.App()

stack_name = os.environ.get("CDK_STACK_NAME", "AIOrgProdStack")
account = os.environ.get("AWS_ACCOUNT_ID") or os.environ.get("CDK_DEFAULT_ACCOUNT")
region = os.environ.get("AWS_REGION") or os.environ.get("CDK_DEFAULT_REGION", "us-east-1")

env = cdk.Environment(account=account, region=region) if account else None

AIOrgStack(app, stack_name, env=env)

app.synth()
