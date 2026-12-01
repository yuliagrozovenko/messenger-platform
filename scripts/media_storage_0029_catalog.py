"""Literal0029 schema pins from root's inspected schema-only catalogue.

Root verified all seven literal groups against the original schema-only capture
and all eight legacy trigger bodies/interfaces against the actual owned clone.
Evidence: work/media-0029-pins-root-review-second.json. No runtime authority SQL,
database or mutable migration is read at import. Approval is not restore proof.
"""
import json

PINS_APPROVED = True
PIN_ORIGIN_SHA256 = 'b720ea63f4b3921daa9bdf3ac999f86fac07cbf6879426d7145eff96a69f14b1'
CATALOG_PINS = json.loads(r"""
{
  "tables": [
    {
      "relname": "inbox_storage_births",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_account_usage",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_blobs",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_metadata_slots",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_receive_controls",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_receive_sessions",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_resource_usage",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_scan_jobs",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_source_usage",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_storage_admissions",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_storage_allocations",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_storage_measurements",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_tenant_usage",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "media_uploads",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    },
    {
      "relname": "storage_cleanup_transitions",
      "relrowsecurity": true,
      "relforcerowsecurity": true
    }
  ],
  "functions": [
    {
      "header": {
        "proname": "inbox_change_metadata_v1",
        "prosecdef": false,
        "volatility": "i",
        "parallel": "s",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "receipt inbox_changes",
        "result_definition": "bytea",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.bytea",
        "argument_types": [
          "public.inbox_changes"
        ],
        "all_argument_types": [
          "public.inbox_changes"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "c0cb3f5e10c8702c074982282e0b09f73217384deda67badd984eaa47d6f6167",
      "definition_sha256": "2c66dfeb8942f4c1c9c7145558be63f2c14411177598d5a60f90894cf65d84ba"
    },
    {
      "header": {
        "proname": "inbox_storage_charge",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, bytes_delta bigint, notes_delta bigint, revisions_delta bigint, mentions_delta bigint, markers_delta bigint, labels_delta bigint, saved_replies_delta bigint, changes_delta bigint, receipt_uuid uuid",
        "result_definition": "inbox_resource_usage",
        "language": "plpgsql",
        "return_type_identity": "public.inbox_resource_usage",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.uuid"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.uuid"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "c73910bc45d4f10811aea9fc6b32e52ea08f34be87aec6be5316b4b95da1e8ce",
      "definition_sha256": "2b1301caf42f3887758559b91df92e4565cdafd982da44015fb5271612b33a9a"
    },
    {
      "header": {
        "proname": "inbox_storage_cleanup_guard",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "",
        "result_definition": "trigger",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.trigger",
        "argument_types": [],
        "all_argument_types": [],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "cc1e98f52166cf8568a5c8db9a3de8e008b0b06abd604860fa55f9b1c7dce19e",
      "definition_sha256": "69250d2278e6c842c6a6795be15454c81b214fd18c6ba604e55cc67708d7b6c5"
    },
    {
      "header": {
        "proname": "inbox_storage_equal_guard",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "",
        "result_definition": "trigger",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.trigger",
        "argument_types": [],
        "all_argument_types": [],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "e51e9ee23c303103e3a251780d41fa8cb4a291a78a425ab735c845adf66c8a03",
      "definition_sha256": "1d703beb2eb15e772a103bcdcc386b063704b275502ee34dcdb82738c77182b5"
    },
    {
      "header": {
        "proname": "inbox_storage_parent_receipt_guard",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "",
        "result_definition": "trigger",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.trigger",
        "argument_types": [],
        "all_argument_types": [],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "4503da9ccffb8b111ce7fc7dc6216f94338a8df360d15cf8a9b311a0386c9cdc",
      "definition_sha256": "0d58661ae837d0ad5f3e23f372427ba9fbabe69b375547e5cde6d8520a9b79c4"
    },
    {
      "header": {
        "proname": "inbox_storage_prepare",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid",
        "result_definition": "inbox_resource_usage",
        "language": "plpgsql",
        "return_type_identity": "public.inbox_resource_usage",
        "argument_types": [
          "pg_catalog.uuid"
        ],
        "all_argument_types": [
          "pg_catalog.uuid"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "3ced4d4d9055df2b9a1f83f59ba1cd691f9b820657fab5dea21c39ef7869cbfc",
      "definition_sha256": "193aa5ac56c0b9365b8e22be1800e0ad54e448f9b071d95e3317fdaf0b46fca0"
    },
    {
      "header": {
        "proname": "inbox_storage_protected_guard",
        "prosecdef": false,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "",
        "result_definition": "trigger",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.trigger",
        "argument_types": [],
        "all_argument_types": [],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "1aa3bf76391203d35a78a3a89883fa0de4966db45bdd9132f8803aa9c989a6cf",
      "definition_sha256": "bc509cf3fcb53b07e04ba03e3bbd79a81518ef3a8b0a916cb8c773da0b7e2d3b"
    },
    {
      "header": {
        "proname": "inbox_storage_receipt_guard",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "",
        "result_definition": "trigger",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.trigger",
        "argument_types": [],
        "all_argument_types": [],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "ed261a793b48665eb504a18b86e2758a77a3e8f569b23e692c2b11cc22b1ba85",
      "definition_sha256": "693ac3f8cc849ad1ef2b72738906083e4354263a447dccc895558f857d9e1ba3"
    },
    {
      "header": {
        "proname": "inbox_storage_source_delta",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "",
        "result_definition": "trigger",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.trigger",
        "argument_types": [],
        "all_argument_types": [],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "dcb600170fe88a04e678e0b53bd4f81f80aea8191ab52e771f632780af3f6e76",
      "definition_sha256": "67dae915a6bf6800e06e9253d36f485e18a51400bacb8146836fcb61c2cfde98"
    },
    {
      "header": {
        "proname": "media_actor_validate",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "actor jsonb",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.jsonb"
        ],
        "all_argument_types": [
          "pg_catalog.jsonb"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "2f10151f7df5b6248ea34acb7766dd4cfe95b5e91dc58b32ca2d9575cc57ed26",
      "definition_sha256": "7363f0c13d879c58bf0b98290ebde20de621465eebe336cf4c1fd1eeea99534d"
    },
    {
      "header": {
        "proname": "media_allocation_delta",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "",
        "result_definition": "trigger",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.trigger",
        "argument_types": [],
        "all_argument_types": [],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "b5f317e5d65bdc7b705e0353e35c7100366512c8d0108e8b9e87ac565ab4aedb",
      "definition_sha256": "c6a50051581171540cb80d559870c0d3cc0971523f76a8fe491051ec2c7888d0"
    },
    {
      "header": {
        "proname": "media_bulk_lock",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, upload_uuids uuid[]",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog._uuid"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog._uuid"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "05c88816a40d6d8006200586b7c160cab0f9624d0d97d536d0fceafee791bdc8",
      "definition_sha256": "bcb462b44dd5ecc6c2af51952cc339c52a74a95740d692cc4aa73661bc4278e2"
    },
    {
      "header": {
        "proname": "media_bytes_commit",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, actor jsonb, upload_uuid uuid, lease_uuid uuid, lease_generation bigint, plaintext_bytes bigint, plaintext_sha256 text, ciphertext bytea, payload_nonce bytea, wrapped_dek bytea, wrap_nonce bytea, key_id text, aad_version integer, wrap_version bigint",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.text",
          "pg_catalog.bytea",
          "pg_catalog.bytea",
          "pg_catalog.bytea",
          "pg_catalog.bytea",
          "pg_catalog.text",
          "pg_catalog.int4",
          "pg_catalog.int8"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.int8",
          "pg_catalog.int8",
          "pg_catalog.text",
          "pg_catalog.bytea",
          "pg_catalog.bytea",
          "pg_catalog.bytea",
          "pg_catalog.bytea",
          "pg_catalog.text",
          "pg_catalog.int4",
          "pg_catalog.int8"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "25ccbdc4c4a3ca4d5da891d05cf24b052ede9d5556f44ff2b6e750fef3b49a6a",
      "definition_sha256": "46ca108e01f07a515effc97f17d91b1b46e55e3d023f98fa504445a2ba9dcda4"
    },
    {
      "header": {
        "proname": "media_command_response",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "upload_uuid uuid, committed boolean",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.bool"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.bool"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "23d2f461ffe89038351dc2395a318fe40fd8231cd937e0898d4f11112da81e85",
      "definition_sha256": "9ec16c43bc3137c2f29974900b90c752defa3e05b810861637c710c47580fdff"
    },
    {
      "header": {
        "proname": "media_commit_replay",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, actor jsonb, upload_uuid uuid, plaintext_bytes bigint, plaintext_sha256 text",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.int8",
          "pg_catalog.text"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.int8",
          "pg_catalog.text"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "72a5c7e35779705e0b6266cda3490055821ead3506bb20fa04e60ab3c781b9d4",
      "definition_sha256": "1d7022f60f868c1ab583ef3b910ca3412e40b4b0b3457017cb411128015a6628"
    },
    {
      "header": {
        "proname": "media_delete",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, actor jsonb, upload_uuid uuid, expected_version bigint, idempotency_key text, request_hash text",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.int8",
          "pg_catalog.text",
          "pg_catalog.text"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.int8",
          "pg_catalog.text",
          "pg_catalog.text"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "6a06b4aa2ec6bc6f957b8aee6d5867f11220497686752e3521c2f3629616465b",
      "definition_sha256": "3893d1e4038c3ebc6d2ecdf292f2413a0c432586adeb1fae77db630cc4c136a1"
    },
    {
      "header": {
        "proname": "media_delete_replay",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, actor jsonb, upload_uuid uuid, expected_version bigint, idempotency_key text, request_hash text",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.int8",
          "pg_catalog.text",
          "pg_catalog.text"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.int8",
          "pg_catalog.text",
          "pg_catalog.text"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "7726af481aaa5111b6351b279090d7ba8a9a0256a7c07e246a61673236748c14",
      "definition_sha256": "bcace0ae94e16204b46064f82de53a6cef5b8fcd9f98f6d1ec9a86b6376ce69e"
    },
    {
      "header": {
        "proname": "media_delete_response",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "upload_uuid uuid",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid"
        ],
        "all_argument_types": [
          "pg_catalog.uuid"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "d5d543074f843623c78abe16b087207fb30528258a97f871fb775e73eaa661ce",
      "definition_sha256": "992a66d430c380f787eaf2064093188676a477ca197099dbd8704da46820772d"
    },
    {
      "header": {
        "proname": "media_dimensions",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "upload_uuid uuid",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid"
        ],
        "all_argument_types": [
          "pg_catalog.uuid"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "2a8a22dca41038b8be440e16afef52227df8db11d73f62157d2c74a971cf623f",
      "definition_sha256": "1717b01a6fac741e174f1481dfea70acf31f8448af0a3b57aeeee8d0b63e7c40"
    },
    {
      "header": {
        "proname": "media_equal_guard",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "",
        "result_definition": "trigger",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.trigger",
        "argument_types": [],
        "all_argument_types": [],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "acaf99358213ce87f26d554d76b3d8b1d80342d5e1fde626fc2d683bc0e83afe",
      "definition_sha256": "e351e406d8062034e2e3e780e53384f783ff802ccec847ee75ecc4421732c284"
    },
    {
      "header": {
        "proname": "media_expire_account",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, maximum integer",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.int4"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.int4"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "efb50a7ca662dc6fa7be1fa362c4729e1c6c9428a566d7dd7c9bd1477cb05003",
      "definition_sha256": "bb51beaa743c6ce03cc142f843e4f26ee0fb9c78f5fce2f41857c1a9d2278d3f"
    },
    {
      "header": {
        "proname": "media_expire_one",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "upload_uuid uuid, now_at timestamp with time zone",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.timestamptz"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.timestamptz"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "9541a1e101f019fb6613d77ab51eaca05e367af9a62ef035f5d96bb311266ae8",
      "definition_sha256": "c1cdb1a36ba6e05066662b13157bb615e23c2f17ff33301f67a294a8f0999cb4"
    },
    {
      "header": {
        "proname": "media_intent_create",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, actor jsonb, upload_uuid uuid, blob_uuid uuid, ticket_uuid uuid, idempotency_key text, request_hash text, declared_bytes bigint, plaintext_sha256 text, declared_mime text, display_filename text",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.text",
          "pg_catalog.text",
          "pg_catalog.int8",
          "pg_catalog.text",
          "pg_catalog.text",
          "pg_catalog.text"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.text",
          "pg_catalog.text",
          "pg_catalog.int8",
          "pg_catalog.text",
          "pg_catalog.text",
          "pg_catalog.text"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "cfa1f14ef87c27a3bb20a2ac655a9038783fb25f51174ac46afb5b7492093a29",
      "definition_sha256": "802e98558477cea0a8341b0a2fab3568b88afe2d9fd4cfd21b180c637a3d4ed4"
    },
    {
      "header": {
        "proname": "media_intent_replay",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, actor jsonb, idempotency_key text, request_hash text",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.text",
          "pg_catalog.text"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.text",
          "pg_catalog.text"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "6b05df0cd554abc6fb1b798dc7a506a000cdca39fcb78c8fa2c0644005bd55bc",
      "definition_sha256": "da6ffa33014ff1b5fb5cfd4f8c4d309e4a953576ad5c47443bbbf8c864e48611"
    },
    {
      "header": {
        "proname": "media_mark_operation",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "upload_uuid uuid",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid"
        ],
        "all_argument_types": [
          "pg_catalog.uuid"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "db7be91b720595f1eb0fee1967d605a8e78c34d96c965b4b63132d0960037ae3",
      "definition_sha256": "915adf05562f986ee37c1ae48438392bd578ca4aee2c961300bfa642b1e15312"
    },
    {
      "header": {
        "proname": "media_metadata_get",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, actor jsonb, upload_uuid uuid",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "c066a725335cb6050f848e40dd89ff20303b6ed5364bdd036a649b9448d757f6",
      "definition_sha256": "7a082b4375136cbda7f042fcecb9490214f5a3b064af827fd66629aaba398def"
    },
    {
      "header": {
        "proname": "media_metadata_list",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, actor jsonb, before_created_at timestamp with time zone, before_upload_uuid uuid, maximum integer",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.timestamptz",
          "pg_catalog.uuid",
          "pg_catalog.int4"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.timestamptz",
          "pg_catalog.uuid",
          "pg_catalog.int4"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "efcb5c887276c7f651a23dfbaacd5f70360acb389e9dfd582e968633038e669d",
      "definition_sha256": "41f1bbc77beedd8c8ff92a285d5a3b017163ae1fb0bd1f5c3a62dfc69e5804ca"
    },
    {
      "header": {
        "proname": "media_object_lock",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, upload_uuid uuid",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "d0baf2136351d12bd6b6ca0fb652f81f8d1cb5cf8d15bfc477a130671f40e74c",
      "definition_sha256": "53b6376359ff7c929cc84d9e4287eb08bce442928c50272ab83e842313498ff3"
    },
    {
      "header": {
        "proname": "media_prepare_usage",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, positive boolean",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.bool"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.bool"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "102a1064c0c6e4726d57bd02b4151140e190a91ef0b99db33b7de2dce129931a",
      "definition_sha256": "22822253156c34e96281e9f11a64e38b93446fbe02e1baaf971096715b232347"
    },
    {
      "header": {
        "proname": "media_protected_guard",
        "prosecdef": false,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "",
        "result_definition": "trigger",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.trigger",
        "argument_types": [],
        "all_argument_types": [],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "749bfd32056ad9f82b1cfa6a7fc9c536155693090146e2abcb0487101ad1fee7",
      "definition_sha256": "8cbe97282c923971181e16a67d339e0cc6849f0723d587406c73b073f1f86bb8"
    },
    {
      "header": {
        "proname": "media_purge_account",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, maximum integer",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.int4"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.int4"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "bfa6c3d7cf3629c89bb80e76899f63c712587584ce00df1141eb059ebcc27b02",
      "definition_sha256": "4c35a43a72e02b9f5f4965d80443a18292d442cea7aed667f5d32b5f0e33ad7b"
    },
    {
      "header": {
        "proname": "media_receive_claim",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, actor jsonb, upload_uuid uuid, ticket_uuid uuid, lease_uuid uuid",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "c2ef5b87267e329921c938fa582330435e93cec0e4c362514b2c22f41971d67f",
      "definition_sha256": "8e1f490330d05e6d9dc6aaee20ba4d11b507a9c1cab0d78bae9ae25c7cb0487c"
    },
    {
      "header": {
        "proname": "media_receive_release",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, actor jsonb, upload_uuid uuid, lease_uuid uuid, lease_generation bigint",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.int8"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.int8"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "8c4fa537f1fc1fc01194d4b60af9e3c3edd97bc929c710ce3e5d52b41ce4a195",
      "definition_sha256": "fcf333fd5d3853ce769710870879d7147fd1108a921f78ef4f638e8296b53a41"
    },
    {
      "header": {
        "proname": "media_safe_metadata",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "upload_uuid uuid, actor jsonb",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.jsonb"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.jsonb"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "cde3c87767c390a06cd533cb707306276e4c7aa976411e8987bb8478b94e1055",
      "definition_sha256": "d501ff44e9efea55bb21e764cc814f275515aa000ff0a8bb068c04ef2808104b"
    },
    {
      "header": {
        "proname": "media_scope_lock",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, account_uuid uuid, conversation_uuid uuid, actor jsonb",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.uuid",
          "pg_catalog.jsonb"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "1ae416dad76748ae71d28b05270314d5658bfaa181c92713f64ee38821905d07",
      "definition_sha256": "45dfabbc83eddefc67f94dc67885b4a71de240fe7e3619f0ded519ad219f452f"
    },
    {
      "header": {
        "proname": "media_scope_resolve",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "tenant_uuid uuid, actor jsonb, upload_uuid uuid",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.jsonb",
          "pg_catalog.uuid"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "6f83178bf1d4474bd164a075adee1a96f71f7fa0489aaaf59dacbc077feb4148",
      "definition_sha256": "68213f8aee1a655d35a61d086d40c6035644e92322a06b66ff63458118ef57b8"
    },
    {
      "header": {
        "proname": "media_slot_envelope",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "upload_uuid uuid, slot_number integer",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.int4"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.int4"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "6bab91cc49e363d38a54f685cedf29df0b74a0d5dbd555a7d8b8e48c29eb8a8c",
      "definition_sha256": "bd76369f5f900285ce973775a825ad982acfbc8cf3a6cd9f5a43ab5a3f8c999d"
    },
    {
      "header": {
        "proname": "media_slot_insert",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "upload_uuid uuid, slot_number integer",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.int4"
        ],
        "all_argument_types": [
          "pg_catalog.uuid",
          "pg_catalog.int4"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "1d32e25ed96e97450a0941b755d20e5598d73be18cfde9fda6c9b44c25e0af89",
      "definition_sha256": "b561a5a461c193782d0ee3a09f3e61f91553c4b8d0b8b52908ada1b330ab6461"
    },
    {
      "header": {
        "proname": "media_source_delta",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "",
        "result_definition": "trigger",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.trigger",
        "argument_types": [],
        "all_argument_types": [],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "4908aebd19c6db9d395788f644d58ea02d83e16758f50d3ca1d033b20a4c2daf",
      "definition_sha256": "719a6deaedb04ccd0cd0dda37611d47c2ceb0156427d063952c893f402b313d4"
    },
    {
      "header": {
        "proname": "media_verify_object",
        "prosecdef": true,
        "volatility": "v",
        "parallel": "u",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "upload_uuid uuid",
        "result_definition": "jsonb",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.jsonb",
        "argument_types": [
          "pg_catalog.uuid"
        ],
        "all_argument_types": [
          "pg_catalog.uuid"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "17416df5ec4ada18eeadccf58da3fe620616678692f4dc8357da9cd2a9f64775",
      "definition_sha256": "65b7b60ca82eab0882056bc4e3a5e2853c68a0fa2dafca72d0605fbc50506433"
    },
    {
      "header": {
        "proname": "storage_canonical_json_v1",
        "prosecdef": false,
        "volatility": "i",
        "parallel": "s",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "payload jsonb",
        "result_definition": "text",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.text",
        "argument_types": [
          "pg_catalog.jsonb"
        ],
        "all_argument_types": [
          "pg_catalog.jsonb"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "40a5bbd9869ff5d795745fe1f141950eb3162ec9ac6a3e77cf1754cc0cf4a007",
      "definition_sha256": "3c7ac72d13c45e876113e7bb41cf354a303395eb235e27282d7546b298b90f42"
    },
    {
      "header": {
        "proname": "storage_json_quote_v1",
        "prosecdef": false,
        "volatility": "i",
        "parallel": "s",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "source_text text, remaining_bytes integer",
        "result_definition": "text",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.text",
        "argument_types": [
          "pg_catalog.text",
          "pg_catalog.int4"
        ],
        "all_argument_types": [
          "pg_catalog.text",
          "pg_catalog.int4"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "0494d132302d8acf1704d19eb190a645701a0536af0459f406e948267d6c1275",
      "definition_sha256": "3f07b656b71b8e21cd1950e85744d3562f28247fd3c53ea54ff021457b74b0a8"
    },
    {
      "header": {
        "proname": "storage_json_walk_v1",
        "prosecdef": false,
        "volatility": "i",
        "parallel": "s",
        "proconfig": [
          "search_path=pg_catalog"
        ],
        "owner": "messenger_media_storage_owner",
        "identity_arguments": "payload jsonb, depth integer, remaining_nodes integer, remaining_bytes integer",
        "result_definition": "TABLE(encoded text, node_count integer, encoded_bytes integer)",
        "language": "plpgsql",
        "return_type_identity": "pg_catalog.record",
        "argument_types": [
          "pg_catalog.jsonb",
          "pg_catalog.int4",
          "pg_catalog.int4",
          "pg_catalog.int4"
        ],
        "all_argument_types": [
          "pg_catalog.jsonb",
          "pg_catalog.int4",
          "pg_catalog.int4",
          "pg_catalog.int4",
          "pg_catalog.text",
          "pg_catalog.int4",
          "pg_catalog.int4"
        ],
        "public_execute": false,
        "function_schema": "public"
      },
      "source_sha256": "ae4c583d0ae62cd0bd4b6c65f1bb24528824611945b08245b9566e083ae96dab",
      "definition_sha256": "3c70453e9c107c680d08c46a505a879653802c83d758156e609118992d57c909"
    }
  ],
  "triggers": [
    {
      "relname": "inbox_changes",
      "tgname": "inbox_storage_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.inbox_changes DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_equal_guard()",
      "function_name": "inbox_storage_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_changes",
      "tgname": "inbox_storage_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_source_delta AFTER INSERT OR DELETE OR UPDATE ON public.inbox_changes FOR EACH ROW EXECUTE FUNCTION inbox_storage_source_delta()",
      "function_name": "inbox_storage_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "inbox_labels",
      "tgname": "inbox_storage_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.inbox_labels DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_equal_guard()",
      "function_name": "inbox_storage_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_labels",
      "tgname": "inbox_storage_parent_receipt_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_parent_receipt_guard AFTER INSERT OR UPDATE ON public.inbox_labels DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_parent_receipt_guard()",
      "function_name": "inbox_storage_parent_receipt_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_labels",
      "tgname": "inbox_storage_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_source_delta AFTER INSERT OR DELETE OR UPDATE ON public.inbox_labels FOR EACH ROW EXECUTE FUNCTION inbox_storage_source_delta()",
      "function_name": "inbox_storage_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "inbox_mention_receipts",
      "tgname": "inbox_storage_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.inbox_mention_receipts DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_equal_guard()",
      "function_name": "inbox_storage_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_mention_receipts",
      "tgname": "inbox_storage_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_source_delta AFTER INSERT OR DELETE OR UPDATE ON public.inbox_mention_receipts FOR EACH ROW EXECUTE FUNCTION inbox_storage_source_delta()",
      "function_name": "inbox_storage_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "inbox_note_mentions",
      "tgname": "inbox_storage_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.inbox_note_mentions DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_equal_guard()",
      "function_name": "inbox_storage_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_note_mentions",
      "tgname": "inbox_storage_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_source_delta AFTER INSERT OR DELETE OR UPDATE ON public.inbox_note_mentions FOR EACH ROW EXECUTE FUNCTION inbox_storage_source_delta()",
      "function_name": "inbox_storage_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "inbox_note_revisions",
      "tgname": "inbox_storage_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.inbox_note_revisions DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_equal_guard()",
      "function_name": "inbox_storage_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_note_revisions",
      "tgname": "inbox_storage_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_source_delta AFTER INSERT OR DELETE OR UPDATE ON public.inbox_note_revisions FOR EACH ROW EXECUTE FUNCTION inbox_storage_source_delta()",
      "function_name": "inbox_storage_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "inbox_notes",
      "tgname": "inbox_storage_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.inbox_notes DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_equal_guard()",
      "function_name": "inbox_storage_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_notes",
      "tgname": "inbox_storage_parent_receipt_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_parent_receipt_guard AFTER INSERT OR UPDATE ON public.inbox_notes DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_parent_receipt_guard()",
      "function_name": "inbox_storage_parent_receipt_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_notes",
      "tgname": "inbox_storage_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_source_delta AFTER INSERT OR DELETE OR UPDATE ON public.inbox_notes FOR EACH ROW EXECUTE FUNCTION inbox_storage_source_delta()",
      "function_name": "inbox_storage_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "inbox_read_markers",
      "tgname": "inbox_storage_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.inbox_read_markers DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_equal_guard()",
      "function_name": "inbox_storage_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_read_markers",
      "tgname": "inbox_storage_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_source_delta AFTER INSERT OR DELETE OR UPDATE ON public.inbox_read_markers FOR EACH ROW EXECUTE FUNCTION inbox_storage_source_delta()",
      "function_name": "inbox_storage_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "inbox_resource_usage",
      "tgname": "inbox_storage_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.inbox_resource_usage DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_equal_guard()",
      "function_name": "inbox_storage_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_saved_replies",
      "tgname": "inbox_storage_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.inbox_saved_replies DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_equal_guard()",
      "function_name": "inbox_storage_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_saved_replies",
      "tgname": "inbox_storage_parent_receipt_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_parent_receipt_guard AFTER INSERT OR UPDATE ON public.inbox_saved_replies DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_parent_receipt_guard()",
      "function_name": "inbox_storage_parent_receipt_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_saved_replies",
      "tgname": "inbox_storage_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_source_delta AFTER INSERT OR DELETE OR UPDATE ON public.inbox_saved_replies FOR EACH ROW EXECUTE FUNCTION inbox_storage_source_delta()",
      "function_name": "inbox_storage_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "inbox_saved_reply_revisions",
      "tgname": "inbox_storage_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.inbox_saved_reply_revisions DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_equal_guard()",
      "function_name": "inbox_storage_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_saved_reply_revisions",
      "tgname": "inbox_storage_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_source_delta AFTER INSERT OR DELETE OR UPDATE ON public.inbox_saved_reply_revisions FOR EACH ROW EXECUTE FUNCTION inbox_storage_source_delta()",
      "function_name": "inbox_storage_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "inbox_storage_births",
      "tgname": "inbox_storage_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.inbox_storage_births FOR EACH ROW EXECUTE FUNCTION inbox_storage_protected_guard()",
      "function_name": "inbox_storage_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "tgname": "inbox_storage_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.inbox_storage_receipt_charges FOR EACH ROW EXECUTE FUNCTION inbox_storage_protected_guard()",
      "function_name": "inbox_storage_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "tgname": "inbox_storage_receipt_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_receipt_guard AFTER INSERT OR UPDATE ON public.inbox_storage_receipt_charges DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_receipt_guard()",
      "function_name": "inbox_storage_receipt_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_account_usage",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_account_usage DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_account_usage",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_account_usage FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_blobs",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_blobs DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_blobs",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_blobs FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_blobs",
      "tgname": "media_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_source_delta AFTER INSERT OR UPDATE ON public.media_blobs FOR EACH ROW EXECUTE FUNCTION media_source_delta()",
      "function_name": "media_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "media_metadata_slots",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_metadata_slots DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_metadata_slots",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_metadata_slots FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_metadata_slots",
      "tgname": "media_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_source_delta AFTER INSERT OR UPDATE ON public.media_metadata_slots FOR EACH ROW EXECUTE FUNCTION media_source_delta()",
      "function_name": "media_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "media_receive_controls",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_receive_controls DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_receive_controls",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_receive_controls FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_receive_controls",
      "tgname": "media_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_source_delta AFTER INSERT OR UPDATE ON public.media_receive_controls FOR EACH ROW EXECUTE FUNCTION media_source_delta()",
      "function_name": "media_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "media_receive_sessions",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_receive_sessions DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_receive_sessions",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_receive_sessions FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_resource_usage",
      "tgname": "inbox_storage_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.media_resource_usage DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_equal_guard()",
      "function_name": "inbox_storage_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_resource_usage",
      "tgname": "inbox_storage_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_resource_usage FOR EACH ROW EXECUTE FUNCTION inbox_storage_protected_guard()",
      "function_name": "inbox_storage_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_resource_usage",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_resource_usage DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_scan_jobs",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_scan_jobs DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_scan_jobs",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_scan_jobs FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_scan_jobs",
      "tgname": "media_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_source_delta AFTER INSERT OR UPDATE ON public.media_scan_jobs FOR EACH ROW EXECUTE FUNCTION media_source_delta()",
      "function_name": "media_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "media_source_usage",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_source_usage DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_source_usage",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_source_usage FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_storage_admissions",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_storage_admissions DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_storage_admissions",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_storage_admissions FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_storage_allocations",
      "tgname": "media_allocation_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_allocation_delta AFTER INSERT OR UPDATE ON public.media_storage_allocations FOR EACH ROW EXECUTE FUNCTION media_allocation_delta()",
      "function_name": "media_allocation_delta",
      "function_schema": "public"
    },
    {
      "relname": "media_storage_allocations",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_storage_allocations DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_storage_allocations",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_storage_allocations FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_storage_measurements",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_storage_measurements DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_storage_measurements",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_storage_measurements FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_tenant_usage",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_tenant_usage DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_tenant_usage",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_tenant_usage FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_uploads",
      "tgname": "media_equal_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.media_uploads DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION media_equal_guard()",
      "function_name": "media_equal_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_uploads",
      "tgname": "media_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.media_uploads FOR EACH ROW EXECUTE FUNCTION media_protected_guard()",
      "function_name": "media_protected_guard",
      "function_schema": "public"
    },
    {
      "relname": "media_uploads",
      "tgname": "media_source_delta",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER media_source_delta AFTER INSERT OR UPDATE ON public.media_uploads FOR EACH ROW EXECUTE FUNCTION media_source_delta()",
      "function_name": "media_source_delta",
      "function_schema": "public"
    },
    {
      "relname": "storage_cleanup_transitions",
      "tgname": "inbox_storage_cleanup_guard",
      "enabled": "O",
      "tgdeferrable": true,
      "tginitdeferred": true,
      "definition": "CREATE CONSTRAINT TRIGGER inbox_storage_cleanup_guard AFTER INSERT OR UPDATE ON public.storage_cleanup_transitions DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inbox_storage_cleanup_guard()",
      "function_name": "inbox_storage_cleanup_guard",
      "function_schema": "public"
    },
    {
      "relname": "storage_cleanup_transitions",
      "tgname": "inbox_storage_protected_guard",
      "enabled": "O",
      "tgdeferrable": false,
      "tginitdeferred": false,
      "definition": "CREATE TRIGGER inbox_storage_protected_guard BEFORE INSERT OR DELETE OR UPDATE ON public.storage_cleanup_transitions FOR EACH ROW EXECUTE FUNCTION inbox_storage_protected_guard()",
      "function_name": "inbox_storage_protected_guard",
      "function_schema": "public"
    }
  ],
  "policies": [
    {
      "tablename": "billing_periods",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "billing_subscriptions",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "conversations",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_changes",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_labels",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_mention_receipts",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_note_mentions",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_note_revisions",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_notes",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_read_markers",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_resource_usage",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_saved_replies",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_saved_reply_revisions",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_storage_births",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "inbox_storage_receipt_charges",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_account_usage",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_blobs",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_metadata_slots",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_receive_controls",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_receive_sessions",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_resource_usage",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_scan_jobs",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_source_usage",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_storage_admissions",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_storage_allocations",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_storage_measurements",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_tenant_usage",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "media_uploads",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "memberships",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "messenger_accounts",
      "policyname": "media_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    },
    {
      "tablename": "storage_cleanup_transitions",
      "policyname": "inbox_storage_owner",
      "permissive": "PERMISSIVE",
      "roles": [
        "messenger_media_storage_owner"
      ],
      "cmd": "ALL",
      "qual": "true",
      "with_check": "true"
    }
  ],
  "constraints": [
    {
      "relname": "inbox_storage_births",
      "conname": "ck_inbox_storage_birth_scope",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((((family = 'note'::text) AND (note_id = object_id) AND (conversation_id IS NOT NULL) AND (note_id IS NOT NULL) AND (label_id IS NULL) AND (saved_reply_id IS NULL)) OR ((family = 'label'::text) AND (label_id = object_id) AND (label_id IS NOT NULL) AND (conversation_id IS NULL) AND (note_id IS NULL) AND (saved_reply_id IS NULL)) OR ((family = 'saved_reply'::text) AND (saved_reply_id = object_id) AND (saved_reply_id IS NOT NULL) AND (conversation_id IS NULL) AND (note_id IS NULL) AND (label_id IS NULL))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_births",
      "conname": "ck_inbox_storage_birth_xid",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK (((born_xid >= (1)::numeric) AND (born_xid <= '18446744073709551615'::numeric) AND isfinite(born_at)))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_births",
      "conname": "fk_inbox_storage_birth_label",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, label_id) REFERENCES inbox_labels(tenant_id, account_id, id)",
      "referenced_schema": "public",
      "referenced_table": "inbox_labels"
    },
    {
      "relname": "inbox_storage_births",
      "conname": "fk_inbox_storage_birth_note",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id, note_id) REFERENCES inbox_notes(tenant_id, account_id, conversation_id, id)",
      "referenced_schema": "public",
      "referenced_table": "inbox_notes"
    },
    {
      "relname": "inbox_storage_births",
      "conname": "fk_inbox_storage_birth_reply",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, saved_reply_id) REFERENCES inbox_saved_replies(tenant_id, account_id, id)",
      "referenced_schema": "public",
      "referenced_table": "inbox_saved_replies"
    },
    {
      "relname": "inbox_storage_births",
      "conname": "inbox_storage_births_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_births",
      "conname": "inbox_storage_births_born_at_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL born_at",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_births",
      "conname": "inbox_storage_births_born_xid_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL born_xid",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_births",
      "conname": "inbox_storage_births_family_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL family",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_births",
      "conname": "inbox_storage_births_object_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL object_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_births",
      "conname": "inbox_storage_births_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (tenant_id, family, object_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_births",
      "conname": "inbox_storage_births_tenant_id_fkey",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id) REFERENCES workspaces(id)",
      "referenced_schema": "public",
      "referenced_table": "workspaces"
    },
    {
      "relname": "inbox_storage_births",
      "conname": "inbox_storage_births_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "ck_inbox_storage_receipt_bounds",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK (((inserted_xid >= (1)::numeric) AND (inserted_xid <= '18446744073709551615'::numeric) AND ((canonical_bytes >= 1) AND (canonical_bytes <= 32768)) AND (receipt_sequence > 0)))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "fk_inbox_storage_receipt_scope",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, receipt_sequence) REFERENCES inbox_changes(tenant_id, account_id, sequence)",
      "referenced_schema": "public",
      "referenced_table": "inbox_changes"
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "inbox_storage_receipt_charges_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "inbox_storage_receipt_charges_canonical_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL canonical_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "inbox_storage_receipt_charges_charged_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL charged",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "inbox_storage_receipt_charges_inserted_xid_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL inserted_xid",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "inbox_storage_receipt_charges_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (receipt_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "inbox_storage_receipt_charges_receipt_id_fkey",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (receipt_id) REFERENCES inbox_changes(id)",
      "referenced_schema": "public",
      "referenced_table": "inbox_changes"
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "inbox_storage_receipt_charges_receipt_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL receipt_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "inbox_storage_receipt_charges_receipt_sequence_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL receipt_sequence",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "inbox_storage_receipt_charges_tenant_id_fkey",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id) REFERENCES workspaces(id)",
      "referenced_schema": "public",
      "referenced_table": "workspaces"
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "conname": "inbox_storage_receipt_charges_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_account_usage",
      "conname": "ck_media_account_usage",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((((pending >= 0) AND (pending <= 20)) AND ((measured_pending >= 0) AND (measured_pending <= 20))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_account_usage",
      "conname": "fk_media_account_usage",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id) REFERENCES messenger_accounts(tenant_id, id)",
      "referenced_schema": "public",
      "referenced_table": "messenger_accounts"
    },
    {
      "relname": "media_account_usage",
      "conname": "media_account_usage_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_account_usage",
      "conname": "media_account_usage_measured_pending_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL measured_pending",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_account_usage",
      "conname": "media_account_usage_pending_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL pending",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_account_usage",
      "conname": "media_account_usage_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (tenant_id, account_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_account_usage",
      "conname": "media_account_usage_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "ck_media_blob_identity",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((((plaintext_bytes >= 1) AND (plaintext_bytes <= 2097152)) AND (plaintext_sha256 ~ '^[0-9a-f]{64}$'::text) AND (declared_mime = ANY (ARRAY['image/png'::text, 'text/plain'::text])) AND (octet_length(payload_nonce) = 12) AND (octet_length(wrap_nonce) = 12) AND (key_id ~ '^[a-z0-9][a-z0-9_-]{0,31}$'::text) AND (aad_version = 1) AND (wrap_version > 0) AND isfinite(created_at)))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "ck_media_blob_payload",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((((ciphertext IS NOT NULL) AND (octet_length(ciphertext) = (plaintext_bytes + 16)) AND (wrapped_dek IS NOT NULL) AND (octet_length(wrapped_dek) = 48) AND (purged_at IS NULL)) OR ((ciphertext IS NULL) AND (wrapped_dek IS NULL) AND (purged_at IS NOT NULL) AND isfinite(purged_at))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "fk_media_blob_upload",
      "kind": "f",
      "condeferrable": true,
      "condeferred": true,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id, upload_id) REFERENCES media_uploads(tenant_id, account_id, conversation_id, id) DEFERRABLE INITIALLY DEFERRED",
      "referenced_schema": "public",
      "referenced_table": "media_uploads"
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_aad_version_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL aad_version",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_blob_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL blob_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_conversation_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL conversation_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_created_at_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL created_at",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_declared_mime_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL declared_mime",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_key_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL key_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_key_id_wrap_nonce_key",
      "kind": "u",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "UNIQUE (key_id, wrap_nonce)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_payload_nonce_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL payload_nonce",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (blob_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_plaintext_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL plaintext_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_plaintext_sha256_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL plaintext_sha256",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_tenant_id_account_id_conversation_id_upload_id__key",
      "kind": "u",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "UNIQUE (tenant_id, account_id, conversation_id, upload_id, blob_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_upload_id_key",
      "kind": "u",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "UNIQUE (upload_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_upload_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL upload_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_wrap_nonce_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL wrap_nonce",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_blobs",
      "conname": "media_blobs_wrap_version_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL wrap_version",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_metadata_slots",
      "conname": "ck_media_slot",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK (((slot = ANY (ARRAY[1, 2, 3, 4, 5, 21, 22, 23])) AND (jsonb_typeof(envelope) = 'object'::text) AND ((canonical_bytes >= 1) AND (canonical_bytes <= 2048)) AND (octet_length((envelope)::text) <= 8192)))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_metadata_slots",
      "conname": "fk_media_slot_upload",
      "kind": "f",
      "condeferrable": true,
      "condeferred": true,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id, upload_id) REFERENCES media_uploads(tenant_id, account_id, conversation_id, id) DEFERRABLE INITIALLY DEFERRED",
      "referenced_schema": "public",
      "referenced_table": "media_uploads"
    },
    {
      "relname": "media_metadata_slots",
      "conname": "media_metadata_slots_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_metadata_slots",
      "conname": "media_metadata_slots_canonical_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL canonical_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_metadata_slots",
      "conname": "media_metadata_slots_conversation_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL conversation_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_metadata_slots",
      "conname": "media_metadata_slots_envelope_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL envelope",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_metadata_slots",
      "conname": "media_metadata_slots_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (upload_id, slot)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_metadata_slots",
      "conname": "media_metadata_slots_slot_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL slot",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_metadata_slots",
      "conname": "media_metadata_slots_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_metadata_slots",
      "conname": "media_metadata_slots_upload_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL upload_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_controls",
      "conname": "ck_media_receive",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((((generation >= 0) AND (generation <= 32)) AND (state = ANY (ARRAY['idle'::text, 'held'::text, 'committed'::text])) AND (((generation = 0) AND (lease_id IS NULL) AND (state = 'idle'::text) AND (acquired_at IS NULL) AND (deadline IS NULL)) OR ((generation > 0) AND (lease_id IS NOT NULL) AND (acquired_at IS NOT NULL) AND (deadline IS NOT NULL) AND isfinite(acquired_at) AND isfinite(deadline) AND (deadline > acquired_at) AND (deadline <= (acquired_at + '00:00:15'::interval))))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_controls",
      "conname": "fk_media_receive_upload",
      "kind": "f",
      "condeferrable": true,
      "condeferred": true,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id, upload_id) REFERENCES media_uploads(tenant_id, account_id, conversation_id, id) DEFERRABLE INITIALLY DEFERRED",
      "referenced_schema": "public",
      "referenced_table": "media_uploads"
    },
    {
      "relname": "media_receive_controls",
      "conname": "media_receive_controls_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_controls",
      "conname": "media_receive_controls_conversation_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL conversation_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_controls",
      "conname": "media_receive_controls_generation_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL generation",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_controls",
      "conname": "media_receive_controls_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (upload_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_controls",
      "conname": "media_receive_controls_session_id_fkey",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (session_id) REFERENCES media_receive_sessions(session_id)",
      "referenced_schema": "public",
      "referenced_table": "media_receive_sessions"
    },
    {
      "relname": "media_receive_controls",
      "conname": "media_receive_controls_session_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL session_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_controls",
      "conname": "media_receive_controls_state_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL state",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_controls",
      "conname": "media_receive_controls_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_controls",
      "conname": "media_receive_controls_upload_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL upload_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_sessions",
      "conname": "ck_media_receive_sessions",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((((held >= 0) AND (held <= 2)) AND ((measured_held >= 0) AND (measured_held <= 2))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_sessions",
      "conname": "fk_media_receive_session",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (user_id, session_id) REFERENCES user_sessions(user_id, id)",
      "referenced_schema": "public",
      "referenced_table": "user_sessions"
    },
    {
      "relname": "media_receive_sessions",
      "conname": "media_receive_sessions_held_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL held",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_sessions",
      "conname": "media_receive_sessions_measured_held_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL measured_held",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_sessions",
      "conname": "media_receive_sessions_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (session_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_sessions",
      "conname": "media_receive_sessions_session_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL session_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_receive_sessions",
      "conname": "media_receive_sessions_user_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL user_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "ck_media_resource_bounds",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK (((inbox_measured_bytes >= 0) AND (inbox_measured_notes >= 0) AND (inbox_measured_revisions >= 0) AND (inbox_measured_mentions >= 0) AND (inbox_measured_markers >= 0) AND (inbox_measured_labels >= 0) AND (inbox_measured_saved_replies >= 0) AND (inbox_measured_changes >= 0) AND (media_payload_reserved_bytes >= 0) AND (media_payload_retained_bytes >= 0) AND (media_metadata_reserved_bytes >= 0) AND (media_metadata_retained_bytes >= 0) AND ((prepared_xid >= (0)::numeric) AND (prepared_xid <= '18446744073709551615'::numeric)) AND (policy_version = 1) AND isfinite(updated_at)))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_inbox_measured_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL inbox_measured_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_inbox_measured_changes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL inbox_measured_changes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_inbox_measured_labels_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL inbox_measured_labels",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_inbox_measured_markers_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL inbox_measured_markers",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_inbox_measured_mentions_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL inbox_measured_mentions",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_inbox_measured_notes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL inbox_measured_notes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_inbox_measured_revisions_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL inbox_measured_revisions",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_inbox_measured_saved_replies_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL inbox_measured_saved_replies",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_media_metadata_reserved_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL media_metadata_reserved_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_media_metadata_retained_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL media_metadata_retained_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_media_payload_reserved_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL media_payload_reserved_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_media_payload_retained_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL media_payload_retained_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (tenant_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_policy_version_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL policy_version",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_prepared_xid_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL prepared_xid",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_tenant_id_fkey",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id) REFERENCES workspaces(id)",
      "referenced_schema": "public",
      "referenced_table": "workspaces"
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_resource_usage",
      "conname": "media_resource_usage_updated_at_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL updated_at",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "ck_media_job",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK (((required_profile = 1) AND isfinite(created_at) AND isfinite(scan_expires_at) AND (scan_expires_at > created_at) AND (scan_expires_at <= (created_at + '01:00:00'::interval)) AND (((state = 'pending'::text) AND (terminal_at IS NULL)) OR ((state = ANY (ARRAY['canceled'::text, 'expired'::text])) AND (terminal_at IS NOT NULL) AND isfinite(terminal_at)))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "fk_media_job_upload",
      "kind": "f",
      "condeferrable": true,
      "condeferred": true,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id, upload_id) REFERENCES media_uploads(tenant_id, account_id, conversation_id, id) DEFERRABLE INITIALLY DEFERRED",
      "referenced_schema": "public",
      "referenced_table": "media_uploads"
    },
    {
      "relname": "media_scan_jobs",
      "conname": "media_scan_jobs_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "media_scan_jobs_conversation_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL conversation_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "media_scan_jobs_created_at_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL created_at",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "media_scan_jobs_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "media_scan_jobs_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "media_scan_jobs_required_profile_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL required_profile",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "media_scan_jobs_scan_expires_at_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL scan_expires_at",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "media_scan_jobs_state_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL state",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "media_scan_jobs_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "media_scan_jobs_upload_id_key",
      "kind": "u",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "UNIQUE (upload_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_scan_jobs",
      "conname": "media_scan_jobs_upload_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL upload_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_source_usage",
      "conname": "ck_media_source_usage",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK (((payload_reserved >= 0) AND (payload_retained >= 0) AND (metadata_reserved >= 0) AND (metadata_retained >= 0) AND (objects >= 0) AND (pending >= 0) AND (jobs >= 0) AND (receives >= 0) AND (objects <= 10000) AND (pending <= 100) AND (jobs <= 10000) AND (receives <= 100)))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_source_usage",
      "conname": "media_source_usage_jobs_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL jobs",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_source_usage",
      "conname": "media_source_usage_metadata_reserved_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL metadata_reserved",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_source_usage",
      "conname": "media_source_usage_metadata_retained_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL metadata_retained",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_source_usage",
      "conname": "media_source_usage_objects_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL objects",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_source_usage",
      "conname": "media_source_usage_payload_reserved_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL payload_reserved",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_source_usage",
      "conname": "media_source_usage_payload_retained_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL payload_retained",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_source_usage",
      "conname": "media_source_usage_pending_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL pending",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_source_usage",
      "conname": "media_source_usage_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (tenant_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_source_usage",
      "conname": "media_source_usage_receives_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL receives",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_source_usage",
      "conname": "media_source_usage_tenant_id_fkey",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id) REFERENCES workspaces(id)",
      "referenced_schema": "public",
      "referenced_table": "workspaces"
    },
    {
      "relname": "media_source_usage",
      "conname": "media_source_usage_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "ck_media_admission",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((((declared_bytes >= 1) AND (declared_bytes <= 2097152)) AND (metadata_budget = 65536) AND ((admitted_xid >= (1)::numeric) AND (admitted_xid <= '18446744073709551615'::numeric)) AND isfinite(admitted_at) AND (cap_bytes >= 0) AND (occupied_before >= 0) AND ((((occupied_before)::numeric + (declared_bytes)::numeric) + (metadata_budget)::numeric) <= (cap_bytes)::numeric)))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "fk_media_admission_conversation",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id) REFERENCES conversations(tenant_id, account_id, id)",
      "referenced_schema": "public",
      "referenced_table": "conversations"
    },
    {
      "relname": "media_storage_admissions",
      "conname": "fk_media_admission_period",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, subscription_id, period_id) REFERENCES billing_periods(tenant_id, subscription_id, id)",
      "referenced_schema": "public",
      "referenced_table": "billing_periods"
    },
    {
      "relname": "media_storage_admissions",
      "conname": "fk_media_admission_subscription",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, subscription_id) REFERENCES billing_subscriptions(tenant_id, id)",
      "referenced_schema": "public",
      "referenced_table": "billing_subscriptions"
    },
    {
      "relname": "media_storage_admissions",
      "conname": "fk_media_admission_upload",
      "kind": "f",
      "condeferrable": true,
      "condeferred": true,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id, upload_id) REFERENCES media_uploads(tenant_id, account_id, conversation_id, id) DEFERRABLE INITIALLY DEFERRED",
      "referenced_schema": "public",
      "referenced_table": "media_uploads"
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_admitted_at_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL admitted_at",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_admitted_xid_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL admitted_xid",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_cap_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL cap_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_conversation_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL conversation_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_declared_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL declared_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_metadata_budget_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL metadata_budget",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_occupied_before_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL occupied_before",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_period_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL period_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (upload_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_subscription_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL subscription_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_tenant_id_account_id_conversation__key",
      "kind": "u",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "UNIQUE (tenant_id, account_id, conversation_id, upload_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_tenant_id_fkey",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id) REFERENCES workspaces(id)",
      "referenced_schema": "public",
      "referenced_table": "workspaces"
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_admissions",
      "conname": "media_storage_admissions_upload_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL upload_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "ck_media_allocation",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK (((payload_reserved >= 0) AND (payload_retained >= 0) AND (metadata_reserved >= 0) AND (metadata_retained >= 0) AND (objects >= 0) AND (pending >= 0) AND (jobs >= 0) AND (receives >= 0) AND ((payload_reserved + payload_retained) <= 2097152) AND ((metadata_reserved + metadata_retained) = 65536) AND (objects = 1) AND (pending <= 1) AND (jobs <= 1) AND (receives <= 1) AND ((operation_xid >= (1)::numeric) AND (operation_xid <= '18446744073709551615'::numeric))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "fk_media_allocation_upload",
      "kind": "f",
      "condeferrable": true,
      "condeferred": true,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id, upload_id) REFERENCES media_uploads(tenant_id, account_id, conversation_id, id) DEFERRABLE INITIALLY DEFERRED",
      "referenced_schema": "public",
      "referenced_table": "media_uploads"
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_conversation_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL conversation_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_jobs_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL jobs",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_metadata_reserved_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL metadata_reserved",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_metadata_retained_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL metadata_retained",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_objects_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL objects",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_operation_xid_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL operation_xid",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_payload_reserved_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL payload_reserved",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_payload_retained_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL payload_retained",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_pending_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL pending",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (upload_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_receives_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL receives",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_allocations",
      "conname": "media_storage_allocations_upload_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL upload_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "ck_media_measurement",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK (((payload_reserved >= 0) AND (payload_retained >= 0) AND (metadata_reserved >= 0) AND (metadata_retained >= 0) AND (objects >= 0) AND (pending >= 0) AND (jobs >= 0) AND (receives >= 0) AND ((payload_reserved + payload_retained) <= 2097152) AND ((metadata_reserved + metadata_retained) = 65536) AND (objects = 1) AND (pending <= 1) AND (jobs <= 1) AND (receives <= 1)))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "fk_media_measurement_upload",
      "kind": "f",
      "condeferrable": true,
      "condeferred": true,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id, upload_id) REFERENCES media_uploads(tenant_id, account_id, conversation_id, id) DEFERRABLE INITIALLY DEFERRED",
      "referenced_schema": "public",
      "referenced_table": "media_uploads"
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_conversation_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL conversation_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_jobs_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL jobs",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_metadata_reserved_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL metadata_reserved",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_metadata_retained_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL metadata_retained",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_objects_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL objects",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_payload_reserved_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL payload_reserved",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_payload_retained_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL payload_retained",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_pending_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL pending",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (upload_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_receives_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL receives",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_storage_measurements",
      "conname": "media_storage_measurements_upload_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL upload_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_tenant_usage",
      "conname": "ck_media_tenant_usage",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((((objects >= 0) AND (objects <= 10000)) AND ((pending >= 0) AND (pending <= 100)) AND ((jobs >= 0) AND (jobs <= 10000)) AND ((receives >= 0) AND (receives <= 100))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_tenant_usage",
      "conname": "media_tenant_usage_jobs_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL jobs",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_tenant_usage",
      "conname": "media_tenant_usage_objects_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL objects",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_tenant_usage",
      "conname": "media_tenant_usage_pending_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL pending",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_tenant_usage",
      "conname": "media_tenant_usage_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (tenant_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_tenant_usage",
      "conname": "media_tenant_usage_receives_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL receives",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_tenant_usage",
      "conname": "media_tenant_usage_tenant_id_fkey",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id) REFERENCES workspaces(id)",
      "referenced_schema": "public",
      "referenced_table": "workspaces"
    },
    {
      "relname": "media_tenant_usage",
      "conname": "media_tenant_usage_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "ck_media_upload_delete",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((((deleted_at IS NULL) AND (delete_actor IS NULL) AND (delete_key IS NULL) AND (delete_hash IS NULL) AND (delete_version IS NULL) AND (state <> 'deleted'::text)) OR ((deleted_at IS NOT NULL) AND isfinite(deleted_at) AND (delete_actor IS NOT NULL) AND (octet_length((delete_actor)::text) <= 2048) AND (jsonb_typeof(delete_actor) = 'object'::text) AND (delete_key IS NOT NULL) AND (delete_key ~ '^[!-~]{1,64}$'::text) AND (delete_hash IS NOT NULL) AND (delete_hash ~ '^[0-9a-f]{64}$'::text) AND (delete_version IS NOT NULL) AND (delete_version > 1) AND (delete_version <= version) AND (state = 'deleted'::text))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "ck_media_upload_identity",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((((declared_bytes >= 1) AND (declared_bytes <= 2097152)) AND (plaintext_sha256 ~ '^[0-9a-f]{64}$'::text) AND (request_hash ~ '^[0-9a-f]{64}$'::text) AND (idempotency_key ~ '^[!-~]{1,64}$'::text) AND (declared_mime = ANY (ARRAY['image/png'::text, 'text/plain'::text])) AND ((octet_length(display_filename) >= 1) AND (octet_length(display_filename) <= 256)) AND (required_profile = 1) AND (octet_length((actor)::text) <= 2048) AND (jsonb_typeof(actor) = 'object'::text)))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "ck_media_upload_terminal",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK (((state = ANY (ARRAY['reserved'::text, 'quarantined'::text, 'expired'::text, 'deleted'::text])) AND (((terminal_at IS NULL) AND (terminal_reason IS NULL) AND (terminal_version IS NULL) AND (state = ANY (ARRAY['reserved'::text, 'quarantined'::text]))) OR ((terminal_at IS NOT NULL) AND isfinite(terminal_at) AND (terminal_reason = ANY (ARRAY['deleted'::text, 'intent_expired'::text, 'payload_expired'::text, 'quarantine_expired'::text])) AND (terminal_version IS NOT NULL) AND (terminal_version > 1) AND (terminal_version <= version) AND (state = ANY (ARRAY['expired'::text, 'deleted'::text])))) AND ((state <> 'reserved'::text) OR (committed_at IS NULL)) AND ((state <> 'quarantined'::text) OR (committed_at IS NOT NULL))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "ck_media_upload_time",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((isfinite(created_at) AND isfinite(intent_expires_at) AND isfinite(payload_expires_at) AND (intent_expires_at = (created_at + '00:05:00'::interval)) AND (payload_expires_at = (created_at + '7 days'::interval)) AND (version > 0) AND ((committed_at IS NULL) OR (isfinite(committed_at) AND (committed_at >= created_at) AND (committed_at < intent_expires_at)))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "fk_media_upload_actor",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, uploader_membership_id, uploader_user_id) REFERENCES memberships(tenant_id, id, user_id)",
      "referenced_schema": "public",
      "referenced_table": "memberships"
    },
    {
      "relname": "media_uploads",
      "conname": "fk_media_upload_admission",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id, id) REFERENCES media_storage_admissions(tenant_id, account_id, conversation_id, upload_id)",
      "referenced_schema": "public",
      "referenced_table": "media_storage_admissions"
    },
    {
      "relname": "media_uploads",
      "conname": "fk_media_upload_conversation",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id) REFERENCES conversations(tenant_id, account_id, id)",
      "referenced_schema": "public",
      "referenced_table": "conversations"
    },
    {
      "relname": "media_uploads",
      "conname": "fk_media_upload_session",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (uploader_user_id, uploader_session_id) REFERENCES user_sessions(user_id, id)",
      "referenced_schema": "public",
      "referenced_table": "user_sessions"
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_actor_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL actor",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_blob_id_key",
      "kind": "u",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "UNIQUE (blob_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_blob_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL blob_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_conversation_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL conversation_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_created_at_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL created_at",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_declared_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL declared_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_declared_mime_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL declared_mime",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_display_filename_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL display_filename",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_idempotency_key_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL idempotency_key",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_intent_expires_at_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL intent_expires_at",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_payload_expires_at_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL payload_expires_at",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_plaintext_sha256_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL plaintext_sha256",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_request_hash_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL request_hash",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_required_profile_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL required_profile",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_state_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL state",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_synthetic_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL synthetic",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_tenant_id_account_id_conversation_id_id_key",
      "kind": "u",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "UNIQUE (tenant_id, account_id, conversation_id, id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_tenant_id_account_id_conversation_id_uploader_key",
      "kind": "u",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "UNIQUE (tenant_id, account_id, conversation_id, uploader_user_id, uploader_membership_id, uploader_session_id, idempotency_key)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_tenant_id_fkey",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id) REFERENCES workspaces(id)",
      "referenced_schema": "public",
      "referenced_table": "workspaces"
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_ticket_id_key",
      "kind": "u",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "UNIQUE (ticket_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_ticket_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL ticket_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_uploader_membership_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL uploader_membership_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_uploader_session_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL uploader_session_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_uploader_user_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL uploader_user_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "media_uploads",
      "conname": "media_uploads_version_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL version",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "ck_storage_cleanup_binding",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK (((terminal_version > 1) AND ((transition_xid >= (1)::numeric) AND (transition_xid <= '18446744073709551615'::numeric)) AND isfinite(transitioned_at) AND (((receipt_id IS NULL) AND (receipt_sequence IS NULL) AND (canonical_bytes = 0) AND (bound_at IS NULL)) OR ((receipt_id IS NOT NULL) AND (receipt_sequence IS NOT NULL) AND (receipt_sequence > 0) AND ((canonical_bytes >= 1) AND (canonical_bytes <= 16384)) AND (bound_at IS NOT NULL) AND isfinite(bound_at)))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "ck_storage_cleanup_scope",
      "kind": "c",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "CHECK ((((family = 'note'::text) AND (note_id = object_id) AND (conversation_id IS NOT NULL) AND (note_id IS NOT NULL) AND (label_id IS NULL) AND (saved_reply_id IS NULL)) OR ((family = 'label'::text) AND (label_id = object_id) AND (label_id IS NOT NULL) AND (conversation_id IS NULL) AND (note_id IS NULL) AND (saved_reply_id IS NULL)) OR ((family = 'saved_reply'::text) AND (saved_reply_id = object_id) AND (saved_reply_id IS NOT NULL) AND (conversation_id IS NULL) AND (note_id IS NULL) AND (label_id IS NULL))))",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "fk_storage_cleanup_label",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, label_id) REFERENCES inbox_labels(tenant_id, account_id, id)",
      "referenced_schema": "public",
      "referenced_table": "inbox_labels"
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "fk_storage_cleanup_note",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, conversation_id, note_id) REFERENCES inbox_notes(tenant_id, account_id, conversation_id, id)",
      "referenced_schema": "public",
      "referenced_table": "inbox_notes"
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "fk_storage_cleanup_receipt_scope",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, receipt_sequence) REFERENCES inbox_changes(tenant_id, account_id, sequence)",
      "referenced_schema": "public",
      "referenced_table": "inbox_changes"
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "fk_storage_cleanup_reply",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id, account_id, saved_reply_id) REFERENCES inbox_saved_replies(tenant_id, account_id, id)",
      "referenced_schema": "public",
      "referenced_table": "inbox_saved_replies"
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_account_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL account_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_canonical_bytes_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL canonical_bytes",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_cleanup_exempt_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL cleanup_exempt",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_family_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL family",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_object_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL object_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_pkey",
      "kind": "p",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "PRIMARY KEY (tenant_id, family, object_id)",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_receipt_id_fkey",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (receipt_id) REFERENCES inbox_changes(id)",
      "referenced_schema": "public",
      "referenced_table": "inbox_changes"
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_tenant_id_fkey",
      "kind": "f",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "FOREIGN KEY (tenant_id) REFERENCES workspaces(id)",
      "referenced_schema": "public",
      "referenced_table": "workspaces"
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_tenant_id_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL tenant_id",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_terminal_version_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL terminal_version",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_transition_xid_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL transition_xid",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "storage_cleanup_transitions_transitioned_at_not_null",
      "kind": "n",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "NOT NULL transitioned_at",
      "referenced_schema": null,
      "referenced_table": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "conname": "uq_storage_cleanup_receipt",
      "kind": "u",
      "condeferrable": false,
      "condeferred": false,
      "convalidated": true,
      "definition": "UNIQUE (receipt_id)",
      "referenced_schema": null,
      "referenced_table": null
    }
  ],
  "indexes": [
    {
      "tablename": "inbox_changes",
      "indexname": "uq_inbox_storage_label_receipt",
      "indexdef": "CREATE UNIQUE INDEX uq_inbox_storage_label_receipt ON public.inbox_changes USING btree (tenant_id, account_id, label_id, object_version) WHERE (label_id IS NOT NULL)"
    },
    {
      "tablename": "inbox_changes",
      "indexname": "uq_inbox_storage_note_receipt",
      "indexdef": "CREATE UNIQUE INDEX uq_inbox_storage_note_receipt ON public.inbox_changes USING btree (tenant_id, account_id, note_id, object_version) WHERE (note_id IS NOT NULL)"
    },
    {
      "tablename": "inbox_changes",
      "indexname": "uq_inbox_storage_reply_receipt",
      "indexdef": "CREATE UNIQUE INDEX uq_inbox_storage_reply_receipt ON public.inbox_changes USING btree (tenant_id, account_id, saved_reply_id, object_version) WHERE (saved_reply_id IS NOT NULL)"
    },
    {
      "tablename": "inbox_storage_births",
      "indexname": "inbox_storage_births_pkey",
      "indexdef": "CREATE UNIQUE INDEX inbox_storage_births_pkey ON public.inbox_storage_births USING btree (tenant_id, family, object_id)"
    },
    {
      "tablename": "inbox_storage_receipt_charges",
      "indexname": "inbox_storage_receipt_charges_pkey",
      "indexdef": "CREATE UNIQUE INDEX inbox_storage_receipt_charges_pkey ON public.inbox_storage_receipt_charges USING btree (receipt_id)"
    },
    {
      "tablename": "media_account_usage",
      "indexname": "media_account_usage_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_account_usage_pkey ON public.media_account_usage USING btree (tenant_id, account_id)"
    },
    {
      "tablename": "media_blobs",
      "indexname": "media_blobs_key_id_wrap_nonce_key",
      "indexdef": "CREATE UNIQUE INDEX media_blobs_key_id_wrap_nonce_key ON public.media_blobs USING btree (key_id, wrap_nonce)"
    },
    {
      "tablename": "media_blobs",
      "indexname": "media_blobs_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_blobs_pkey ON public.media_blobs USING btree (blob_id)"
    },
    {
      "tablename": "media_blobs",
      "indexname": "media_blobs_tenant_id_account_id_conversation_id_upload_id__key",
      "indexdef": "CREATE UNIQUE INDEX media_blobs_tenant_id_account_id_conversation_id_upload_id__key ON public.media_blobs USING btree (tenant_id, account_id, conversation_id, upload_id, blob_id)"
    },
    {
      "tablename": "media_blobs",
      "indexname": "media_blobs_upload_id_key",
      "indexdef": "CREATE UNIQUE INDEX media_blobs_upload_id_key ON public.media_blobs USING btree (upload_id)"
    },
    {
      "tablename": "media_metadata_slots",
      "indexname": "media_metadata_slots_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_metadata_slots_pkey ON public.media_metadata_slots USING btree (upload_id, slot)"
    },
    {
      "tablename": "media_receive_controls",
      "indexname": "ix_media_receive_held",
      "indexdef": "CREATE INDEX ix_media_receive_held ON public.media_receive_controls USING btree (session_id, state, deadline, upload_id)"
    },
    {
      "tablename": "media_receive_controls",
      "indexname": "media_receive_controls_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_receive_controls_pkey ON public.media_receive_controls USING btree (upload_id)"
    },
    {
      "tablename": "media_receive_sessions",
      "indexname": "media_receive_sessions_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_receive_sessions_pkey ON public.media_receive_sessions USING btree (session_id)"
    },
    {
      "tablename": "media_resource_usage",
      "indexname": "media_resource_usage_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_resource_usage_pkey ON public.media_resource_usage USING btree (tenant_id)"
    },
    {
      "tablename": "media_scan_jobs",
      "indexname": "ix_media_job_expiry",
      "indexdef": "CREATE INDEX ix_media_job_expiry ON public.media_scan_jobs USING btree (tenant_id, account_id, state, scan_expires_at, upload_id)"
    },
    {
      "tablename": "media_scan_jobs",
      "indexname": "media_scan_jobs_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_scan_jobs_pkey ON public.media_scan_jobs USING btree (id)"
    },
    {
      "tablename": "media_scan_jobs",
      "indexname": "media_scan_jobs_upload_id_key",
      "indexdef": "CREATE UNIQUE INDEX media_scan_jobs_upload_id_key ON public.media_scan_jobs USING btree (upload_id)"
    },
    {
      "tablename": "media_source_usage",
      "indexname": "media_source_usage_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_source_usage_pkey ON public.media_source_usage USING btree (tenant_id)"
    },
    {
      "tablename": "media_storage_admissions",
      "indexname": "media_storage_admissions_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_storage_admissions_pkey ON public.media_storage_admissions USING btree (upload_id)"
    },
    {
      "tablename": "media_storage_admissions",
      "indexname": "media_storage_admissions_tenant_id_account_id_conversation__key",
      "indexdef": "CREATE UNIQUE INDEX media_storage_admissions_tenant_id_account_id_conversation__key ON public.media_storage_admissions USING btree (tenant_id, account_id, conversation_id, upload_id)"
    },
    {
      "tablename": "media_storage_allocations",
      "indexname": "media_storage_allocations_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_storage_allocations_pkey ON public.media_storage_allocations USING btree (upload_id)"
    },
    {
      "tablename": "media_storage_measurements",
      "indexname": "media_storage_measurements_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_storage_measurements_pkey ON public.media_storage_measurements USING btree (upload_id)"
    },
    {
      "tablename": "media_tenant_usage",
      "indexname": "media_tenant_usage_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_tenant_usage_pkey ON public.media_tenant_usage USING btree (tenant_id)"
    },
    {
      "tablename": "media_uploads",
      "indexname": "ix_media_upload_expiry",
      "indexdef": "CREATE INDEX ix_media_upload_expiry ON public.media_uploads USING btree (tenant_id, account_id, state, intent_expires_at, id)"
    },
    {
      "tablename": "media_uploads",
      "indexname": "ix_media_upload_listing",
      "indexdef": "CREATE INDEX ix_media_upload_listing ON public.media_uploads USING btree (tenant_id, account_id, conversation_id, created_at DESC, id DESC)"
    },
    {
      "tablename": "media_uploads",
      "indexname": "media_uploads_blob_id_key",
      "indexdef": "CREATE UNIQUE INDEX media_uploads_blob_id_key ON public.media_uploads USING btree (blob_id)"
    },
    {
      "tablename": "media_uploads",
      "indexname": "media_uploads_pkey",
      "indexdef": "CREATE UNIQUE INDEX media_uploads_pkey ON public.media_uploads USING btree (id)"
    },
    {
      "tablename": "media_uploads",
      "indexname": "media_uploads_tenant_id_account_id_conversation_id_id_key",
      "indexdef": "CREATE UNIQUE INDEX media_uploads_tenant_id_account_id_conversation_id_id_key ON public.media_uploads USING btree (tenant_id, account_id, conversation_id, id)"
    },
    {
      "tablename": "media_uploads",
      "indexname": "media_uploads_tenant_id_account_id_conversation_id_uploader_key",
      "indexdef": "CREATE UNIQUE INDEX media_uploads_tenant_id_account_id_conversation_id_uploader_key ON public.media_uploads USING btree (tenant_id, account_id, conversation_id, uploader_user_id, uploader_membership_id, uploader_session_id, idempotency_key)"
    },
    {
      "tablename": "media_uploads",
      "indexname": "media_uploads_ticket_id_key",
      "indexdef": "CREATE UNIQUE INDEX media_uploads_ticket_id_key ON public.media_uploads USING btree (ticket_id)"
    },
    {
      "tablename": "storage_cleanup_transitions",
      "indexname": "storage_cleanup_transitions_pkey",
      "indexdef": "CREATE UNIQUE INDEX storage_cleanup_transitions_pkey ON public.storage_cleanup_transitions USING btree (tenant_id, family, object_id)"
    },
    {
      "tablename": "storage_cleanup_transitions",
      "indexname": "uq_storage_cleanup_receipt",
      "indexdef": "CREATE UNIQUE INDEX uq_storage_cleanup_receipt ON public.storage_cleanup_transitions USING btree (receipt_id)"
    }
  ],
  "columns": [
    {
      "relname": "inbox_storage_births",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_births",
      "attname": "account_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_births",
      "attname": "family",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_births",
      "attname": "object_id",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_births",
      "attname": "conversation_id",
      "attnum": 5,
      "attnotnull": false,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_births",
      "attname": "note_id",
      "attnum": 6,
      "attnotnull": false,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_births",
      "attname": "label_id",
      "attnum": 7,
      "attnotnull": false,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_births",
      "attname": "saved_reply_id",
      "attnum": 8,
      "attnotnull": false,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_births",
      "attname": "born_xid",
      "attnum": 9,
      "attnotnull": true,
      "datatype": "numeric(20,0)",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_births",
      "attname": "born_at",
      "attnum": 10,
      "attnotnull": true,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "attname": "receipt_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "attname": "tenant_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "attname": "account_id",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "attname": "receipt_sequence",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "attname": "inserted_xid",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "numeric(20,0)",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "attname": "canonical_bytes",
      "attnum": 6,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "inbox_storage_receipt_charges",
      "attname": "charged",
      "attnum": 7,
      "attnotnull": true,
      "datatype": "boolean",
      "generated": "",
      "default_expression": "false"
    },
    {
      "relname": "media_account_usage",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_account_usage",
      "attname": "account_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_account_usage",
      "attname": "pending",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_account_usage",
      "attname": "measured_pending",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_blobs",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "account_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "conversation_id",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "upload_id",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "blob_id",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "plaintext_bytes",
      "attnum": 6,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "plaintext_sha256",
      "attnum": 7,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "declared_mime",
      "attnum": 8,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "ciphertext",
      "attnum": 9,
      "attnotnull": false,
      "datatype": "bytea",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "payload_nonce",
      "attnum": 10,
      "attnotnull": true,
      "datatype": "bytea",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "wrapped_dek",
      "attnum": 11,
      "attnotnull": false,
      "datatype": "bytea",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "wrap_nonce",
      "attnum": 12,
      "attnotnull": true,
      "datatype": "bytea",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "key_id",
      "attnum": 13,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "aad_version",
      "attnum": 14,
      "attnotnull": true,
      "datatype": "integer",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "wrap_version",
      "attnum": 15,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "created_at",
      "attnum": 16,
      "attnotnull": true,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_blobs",
      "attname": "purged_at",
      "attnum": 17,
      "attnotnull": false,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_metadata_slots",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_metadata_slots",
      "attname": "account_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_metadata_slots",
      "attname": "conversation_id",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_metadata_slots",
      "attname": "upload_id",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_metadata_slots",
      "attname": "slot",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "smallint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_metadata_slots",
      "attname": "envelope",
      "attnum": 6,
      "attnotnull": true,
      "datatype": "jsonb",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_metadata_slots",
      "attname": "canonical_bytes",
      "attnum": 7,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_receive_controls",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_receive_controls",
      "attname": "account_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_receive_controls",
      "attname": "conversation_id",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_receive_controls",
      "attname": "upload_id",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_receive_controls",
      "attname": "session_id",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_receive_controls",
      "attname": "generation",
      "attnum": 6,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_receive_controls",
      "attname": "lease_id",
      "attnum": 7,
      "attnotnull": false,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_receive_controls",
      "attname": "state",
      "attnum": 8,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": "'idle'::text"
    },
    {
      "relname": "media_receive_controls",
      "attname": "acquired_at",
      "attnum": 9,
      "attnotnull": false,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_receive_controls",
      "attname": "deadline",
      "attnum": 10,
      "attnotnull": false,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_receive_sessions",
      "attname": "session_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_receive_sessions",
      "attname": "user_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_receive_sessions",
      "attname": "held",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_receive_sessions",
      "attname": "measured_held",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_resource_usage",
      "attname": "inbox_measured_bytes",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "inbox_measured_notes",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "inbox_measured_revisions",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "inbox_measured_mentions",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "inbox_measured_markers",
      "attnum": 6,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "inbox_measured_labels",
      "attnum": 7,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "inbox_measured_saved_replies",
      "attnum": 8,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "inbox_measured_changes",
      "attnum": 9,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "media_payload_reserved_bytes",
      "attnum": 10,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "media_payload_retained_bytes",
      "attnum": 11,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "media_metadata_reserved_bytes",
      "attnum": 12,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "media_metadata_retained_bytes",
      "attnum": 13,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "prepared_xid",
      "attnum": 14,
      "attnotnull": true,
      "datatype": "numeric(20,0)",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_resource_usage",
      "attname": "policy_version",
      "attnum": 15,
      "attnotnull": true,
      "datatype": "integer",
      "generated": "",
      "default_expression": "1"
    },
    {
      "relname": "media_resource_usage",
      "attname": "updated_at",
      "attnum": 16,
      "attnotnull": true,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": "now()"
    },
    {
      "relname": "media_scan_jobs",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_scan_jobs",
      "attname": "account_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_scan_jobs",
      "attname": "conversation_id",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_scan_jobs",
      "attname": "upload_id",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_scan_jobs",
      "attname": "id",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_scan_jobs",
      "attname": "required_profile",
      "attnum": 6,
      "attnotnull": true,
      "datatype": "integer",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_scan_jobs",
      "attname": "created_at",
      "attnum": 7,
      "attnotnull": true,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_scan_jobs",
      "attname": "scan_expires_at",
      "attnum": 8,
      "attnotnull": true,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_scan_jobs",
      "attname": "state",
      "attnum": 9,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": "'pending'::text"
    },
    {
      "relname": "media_scan_jobs",
      "attname": "terminal_at",
      "attnum": 10,
      "attnotnull": false,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_source_usage",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_source_usage",
      "attname": "payload_reserved",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_source_usage",
      "attname": "payload_retained",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_source_usage",
      "attname": "metadata_reserved",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_source_usage",
      "attname": "metadata_retained",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_source_usage",
      "attname": "objects",
      "attnum": 6,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_source_usage",
      "attname": "pending",
      "attnum": 7,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_source_usage",
      "attname": "jobs",
      "attnum": 8,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_source_usage",
      "attname": "receives",
      "attnum": 9,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_admissions",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_admissions",
      "attname": "account_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_admissions",
      "attname": "conversation_id",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_admissions",
      "attname": "upload_id",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_admissions",
      "attname": "declared_bytes",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_admissions",
      "attname": "metadata_budget",
      "attnum": 6,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_admissions",
      "attname": "admitted_xid",
      "attnum": 7,
      "attnotnull": true,
      "datatype": "numeric(20,0)",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_admissions",
      "attname": "admitted_at",
      "attnum": 8,
      "attnotnull": true,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_admissions",
      "attname": "subscription_id",
      "attnum": 9,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_admissions",
      "attname": "period_id",
      "attnum": 10,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_admissions",
      "attname": "cap_bytes",
      "attnum": 11,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_admissions",
      "attname": "occupied_before",
      "attnum": 12,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_allocations",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_allocations",
      "attname": "account_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_allocations",
      "attname": "conversation_id",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_allocations",
      "attname": "upload_id",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_allocations",
      "attname": "payload_reserved",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_allocations",
      "attname": "payload_retained",
      "attnum": 6,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_allocations",
      "attname": "metadata_reserved",
      "attnum": 7,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_allocations",
      "attname": "metadata_retained",
      "attnum": 8,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_allocations",
      "attname": "objects",
      "attnum": 9,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_allocations",
      "attname": "pending",
      "attnum": 10,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_allocations",
      "attname": "jobs",
      "attnum": 11,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_allocations",
      "attname": "receives",
      "attnum": 12,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_allocations",
      "attname": "operation_xid",
      "attnum": 13,
      "attnotnull": true,
      "datatype": "numeric(20,0)",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_measurements",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_measurements",
      "attname": "account_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_measurements",
      "attname": "conversation_id",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_measurements",
      "attname": "upload_id",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_storage_measurements",
      "attname": "payload_reserved",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_measurements",
      "attname": "payload_retained",
      "attnum": 6,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_measurements",
      "attname": "metadata_reserved",
      "attnum": 7,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_measurements",
      "attname": "metadata_retained",
      "attnum": 8,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_measurements",
      "attname": "objects",
      "attnum": 9,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_measurements",
      "attname": "pending",
      "attnum": 10,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_measurements",
      "attname": "jobs",
      "attnum": 11,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_storage_measurements",
      "attname": "receives",
      "attnum": 12,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_tenant_usage",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_tenant_usage",
      "attname": "objects",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_tenant_usage",
      "attname": "pending",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_tenant_usage",
      "attname": "jobs",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_tenant_usage",
      "attname": "receives",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "media_uploads",
      "attname": "id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "tenant_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "account_id",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "conversation_id",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "blob_id",
      "attnum": 5,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "ticket_id",
      "attnum": 6,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "actor",
      "attnum": 7,
      "attnotnull": true,
      "datatype": "jsonb",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "uploader_user_id",
      "attnum": 8,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "uploader_membership_id",
      "attnum": 9,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "uploader_session_id",
      "attnum": 10,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "idempotency_key",
      "attnum": 11,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "request_hash",
      "attnum": 12,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "declared_bytes",
      "attnum": 13,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "plaintext_sha256",
      "attnum": 14,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "declared_mime",
      "attnum": 15,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "display_filename",
      "attnum": 16,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "required_profile",
      "attnum": 17,
      "attnotnull": true,
      "datatype": "integer",
      "generated": "",
      "default_expression": "1"
    },
    {
      "relname": "media_uploads",
      "attname": "created_at",
      "attnum": 18,
      "attnotnull": true,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "intent_expires_at",
      "attnum": 19,
      "attnotnull": true,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "payload_expires_at",
      "attnum": 20,
      "attnotnull": true,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "state",
      "attnum": 21,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": "'reserved'::text"
    },
    {
      "relname": "media_uploads",
      "attname": "version",
      "attnum": 22,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "1"
    },
    {
      "relname": "media_uploads",
      "attname": "committed_at",
      "attnum": 23,
      "attnotnull": false,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "terminal_at",
      "attnum": 24,
      "attnotnull": false,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "terminal_reason",
      "attnum": 25,
      "attnotnull": false,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "terminal_version",
      "attnum": 26,
      "attnotnull": false,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "deleted_at",
      "attnum": 27,
      "attnotnull": false,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "delete_actor",
      "attnum": 28,
      "attnotnull": false,
      "datatype": "jsonb",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "delete_key",
      "attnum": 29,
      "attnotnull": false,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "delete_hash",
      "attnum": 30,
      "attnotnull": false,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "delete_version",
      "attnum": 31,
      "attnotnull": false,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "media_uploads",
      "attname": "synthetic",
      "attnum": 32,
      "attnotnull": true,
      "datatype": "boolean",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "tenant_id",
      "attnum": 1,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "account_id",
      "attnum": 2,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "family",
      "attnum": 3,
      "attnotnull": true,
      "datatype": "text",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "object_id",
      "attnum": 4,
      "attnotnull": true,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "conversation_id",
      "attnum": 5,
      "attnotnull": false,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "note_id",
      "attnum": 6,
      "attnotnull": false,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "label_id",
      "attnum": 7,
      "attnotnull": false,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "saved_reply_id",
      "attnum": 8,
      "attnotnull": false,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "terminal_version",
      "attnum": 9,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "transition_xid",
      "attnum": 10,
      "attnotnull": true,
      "datatype": "numeric(20,0)",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "transitioned_at",
      "attnum": 11,
      "attnotnull": true,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "cleanup_exempt",
      "attnum": 12,
      "attnotnull": true,
      "datatype": "boolean",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "receipt_id",
      "attnum": 13,
      "attnotnull": false,
      "datatype": "uuid",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "receipt_sequence",
      "attnum": 14,
      "attnotnull": false,
      "datatype": "bigint",
      "generated": "",
      "default_expression": null
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "canonical_bytes",
      "attnum": 15,
      "attnotnull": true,
      "datatype": "bigint",
      "generated": "",
      "default_expression": "0"
    },
    {
      "relname": "storage_cleanup_transitions",
      "attname": "bound_at",
      "attnum": 16,
      "attnotnull": false,
      "datatype": "timestamp with time zone",
      "generated": "",
      "default_expression": null
    }
  ]
}
""")
