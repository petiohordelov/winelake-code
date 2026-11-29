# Service-linked roles the lake's services need and CI may not create. The
# deploy role has no iam:CreateServiceLinkedRole: an administrator creates
# them here, once per account.

# AgentCore Runtime (the reports agent) creates this on the first
# CreateAgentRuntime of an account and uses it to issue the runtime's
# workload access tokens. Seen in the Task 0 spike, 15.11.2026.
resource "aws_iam_service_linked_role" "agentcore_runtime_identity" {
  aws_service_name = "runtime-identity.bedrock-agentcore.amazonaws.com"
}
