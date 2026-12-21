"""Permission tiers (not implemented yet).

The only place tiers are decided; prompts never grant permissions.

READ tools run directly: search_deals, get_deal, search_contacts, get_contact, get_notes.
GATED tools never touch HubSpot: propose_note, propose_deal_update and draft_email write
an approval item to the queue and return its approval id. A human approves before
anything is executed. No delete, bulk or send tools exist, and none may be added.
"""
