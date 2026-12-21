"""HubSpot CRM v3 client (not implemented yet).

Reads HUBSPOT_BASE_URL and HUBSPOT_TOKEN from the environment. The base URL alone decides
mock (http://mock-hubspot:8081) versus real (https://api.hubapi.com): paths and response
shapes are identical. Only reads, PATCH deals and POST notes are ever called.
"""
