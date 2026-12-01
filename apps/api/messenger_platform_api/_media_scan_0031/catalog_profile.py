"""Frozen PostgreSQL18.6 NOLOGIN local catalogue profile.

Origin: independent committed metadata capture; no application SQL imports.
Only the top-level family rows are sorted. Nested arrays and function
bodies retain their exact order/text. This covers captured fields, not
uncaptured live index flags, all shared dependencies or GUC contents.
"""

CAPTURE_SHA256 = '329da06a0a6fc2c0031f308d45eac38d8a103f6b3b41a74131329093b99ac0af'
SCHEMA_DUMP_SHA256 = '49d0b7d8408f287c8cc9cfc99b8aa1b2338eb0b491129ebc304e972699f0b523'
ORIGIN_REVIEW_SHA256 = '579117e6251e3309cfb9ecc890d602f5ef20862b99df42acb0541f32eaf1f3c6'
PROFILE = "postgresql18.6_postgres_nologin_0031"
# pg_restore reparses fourteen CHECKs with associative Boolean grouping. All
# 398 restored rows were compared to the installation capture. The separately
# qualified restore path uses the exact restored text and other row fields.
RESTORED_CONSTRAINTS_SHA256 = '4dabf00f43870ff7cf4d12d89f811d8142ab73b1e8b5f41a96723c82987c6836'
LOCAL_FAMILY_PINS = {'column_acls': ('list', 15, 'e0f36fd9be1cd4501af88b4f22397b5cc8742c21b01fef1dc82742d7a09080ca'),
 'column_privileges': ('list', 15476, 'a5b4dcc252b56e1000e61f9d407f8d661b354e32298b36c7aa7fbe940f82824a'),
 'columns': ('list', 293, 'cff92727d685193ddb1dfdcc3d9361888476cc99e98b743bf95261452df623cd'),
 'constraints': ('list', 398, '8bb4fa3a02b0311ef50048f4037ac1181b3554a2ff2e3410f2790ec0e7770621'),
 'default_acls': ('list', 0, '4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945'),
 'function_acls': ('list', 120, '8632416435896c0222ce917f983cd9cc9ef04de4b5f343b5a9f63094899be7e6'),
 'function_privileges': ('list', 900, 'c08c4f04483efaa819b9b1a014d8ec3471b6c32f31f1a57bf3bb9510a12e13e5'),
 'functions': ('list', 90, 'd7ce5b5f72514c413291e7c86e45e4e7422234252c9664b09c9cb760623249fa'),
 'indexes': ('list', 56, '29f87a3addef9bb25c6467f7e287f1ccec02e4f3cac3ac032cf959a8e4d51b55'),
 'nonpublic_owner_acls': ('list', 0, '4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945'),
 'ownership_boundary': ('list', 10, '8a271e5dd76fdb4c56d30a90189613784d9ae32b79d574e2a2d6db0bd0887d7f'),
 'parameter_acls': ('list', 0, '4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945'),
 'policies': ('list', 39, '699fdb437209e0c219e682ff585e7e9bdc03edcc84b0611bb17dc9f6eb638532'),
 'principal_column_privileges': ('list',
                                 19712,
                                 '62265a5e7214e188ef558a575242824eabb02be901afed911ec0bc3c01b28d09'),
 'principal_default_acls': ('list', 0, '4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945'),
 'principal_extra_acls': ('list', 4, '067ab6fcde252e9b222c8a6f6074a0abf4a8da033b6cac39e45c31d670c31dec'),
 'principal_function_privileges': ('list',
                                   508,
                                   'bbee162fda9a64157d598b8445682e907e3a5a5881fcd5a65da58bdc2e8ed70a'),
 'principal_object_acls': ('list', 211, 'c5bccb645d6e216c51702ff0946f174813a97990758c324880ed8ce9b2515e56'),
 'principal_ownership': ('list', 4, '222f6d984c357cbcee6c009d58c515f72a187310a72ab2edd66a6d80efd4227f'),
 'principal_schema_privileges': ('list',
                                 4,
                                 'f04a8d940eae5c6a038f6aab4a90cb11cd3a5ff35aa8f9a8802611a4c9224f91'),
 'principal_sequence_privileges': ('list',
                                   0,
                                   '4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945'),
 'principal_table_privileges': ('list',
                                3296,
                                '943c03179d17137dfd8afe59659a57ebd26d7434e2587ecaa135278ec244b33c'),
 'privileges': ('list', 2552, 'b1ecba7f36130d62031cfcdc39cf19bd4c53c9579a2fe3e80209c395b0511687'),
 'revision_protections': ('dict', 6, '57954c43e9a3544eaefa73ac616aadeebefda9f2ba74a184619ec5c72a4ec771'),
 'role_state': ('list', 10, '7d9bed912156a81735e5dc083f5b70c7d96224d9fa732e8b48b38a1c4081bbe7'),
 'schema_acls': ('list', 1, '1529d26add88687faf85f5274a6bc8ca29928daf1a1d9639303115ca5cf94c2c'),
 'schema_head': ('str', None, 'b25fb7bf3b75357ce5a8ba8ca1b2157845d97aba5fee8a0b041dd58ccc8515a2'),
 'table_acls': ('list', 279, '64842dec127aa23d27ef2c8742024be137818ac3aceab0ee08c1b308d6dbfbc6'),
 'table_storage': ('list', 24, 'e39e6f97e59fda163e1c8a3401dad1d4c3c2fadad3ddbb274e5d3fe1bcf393d6'),
 'tables': ('list', 24, '1bb027d9f4be066331758b2a408f7d9cded8294da479d5e7de71991ed9a08745'),
 'triggers': ('list', 75, '329f98d776ccf612b762a47d47bcef5c1d29bdde2b834601e4127cbc5d8e25b0')}
