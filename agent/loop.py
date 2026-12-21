"""Agent tool-use loop (not implemented yet).

Will run the Claude API tool-use cycle: send the conversation, execute the tools Claude
asks for through policy.py, append the results, and repeat until Claude stops. It never
calls HubSpot directly; every tool call goes through policy.py.
"""
