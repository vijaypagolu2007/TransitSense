"""Credential-safe compatibility harness tests; real HTTP never invoked."""
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request
import unittest

from scripts import verify_agent_model as v
from transitsense import gemini


class Reply(BytesIO):
    def getcode(self):
        return 200


def reply(name,args=None,text=None):
    parts=[{"functionCall":{"name":name,"args":args or {}}}]
    if text is not None:
        parts.insert(0,{"text":text})
    return Reply(json.dumps({"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":parts}}]}).encode())


class CredentialsTests(unittest.TestCase):
    def setUp(self):
        temp=self.enterContext(TemporaryDirectory())
        self.file=Path(temp)/".env"
        # Deliberately fake markers; never actual secrets.
        self.key="PRIVATE-fixture-credential-0123456789"
        self.file.write_text("UNRELATED=do_not_execute\nGEMINI_API_KEY='"+self.key+"'\nGEMINI_MODEL=gemini-fixture\n")

    def test_environment_precedence_does_not_read_unused_file(self):
        with patch.object(v,"_read_env",side_effect=AssertionError("Unneeded file read")):
            k,m=v.load_credentials(environ={"GEMINI_API_KEY":self.key,"GEMINI_MODEL":"models/gemini-other"},
                                   env_file=self.file)
        self.assertEqual((k,m),(self.key,"gemini-other"))

    def test_simple_file_credentials_and_partial_precedence(self):
        k,m=v.load_credentials(environ={},env_file=self.file)
        self.assertEqual((k,m),(self.key,"gemini-fixture"))
        k,m=v.load_credentials(environ={"GEMINI_API_KEY":"different-fixture-key"},env_file=self.file)
        self.assertEqual((k,m),("different-fixture-key","gemini-fixture"))

    def test_duplicate_or_unsafe_file_rejected_without_echo(self):
        for contents in (f"GEMINI_API_KEY={self.key}\nGEMINI_API_KEY=duplicate\nGEMINI_MODEL=gemini-fixture",
                         f"GEMINI_API_KEY={self.key}\nGEMINI_MODEL=$(unsafe)",
                         f"GEMINI_API_KEY='{self.key}\nGEMINI_MODEL=gemini-fixture"):
            self.file.write_text(contents)
            with self.assertRaises(v.VerificationError) as error:
                v.load_credentials(environ={},env_file=self.file)
            self.assertNotIn(self.key,str(error.exception))

    def test_missing_configured_values_never_fall_through_to_environment(self):
        self.file.unlink()
        with self.assertRaises(v.VerificationError):
            v.load_credentials(environ={},env_file=self.file)
        # Programmatic API requires explicit nonempty strings too.
        with self.assertRaises(v.VerificationError):
            v.run_compatibility(credentials=(None,"gemini-fixture"))


class CompatibilityTests(unittest.TestCase):
    KEY="PRIVATE-test-key-not-real-0123456789"
    def setUp(self):
        self.enterContext(patch.object(gemini,"_post",side_effect=AssertionError("Actual model must not be called")))

    def test_fixture_paired_production_console_no_actual_requests(self):
        r=v.run_compatibility()
        self.assertTrue(r["all_model_compatibility_checks_passed"])
        self.assertEqual(r["completed_model_scenarios"],2)
        self.assertEqual(r["fixture_model_requests"],7)
        self.assertEqual(r["real_model_request_attempts"],0)
        self.assertEqual(r["live_provider_requests"],0)
        self.assertEqual(r["agent_memory_writes"],0)
        self.assertEqual([x["required_citations"] for x in r["scenarios"]],[2,3])
        self.assertEqual([x["candidate_count"] for x in r["scenarios"]],[2,1])
        self.assertNotIn("PRIVATE-",json.dumps(r))

    def test_mocked_opt_in_real_lane_separate_counts_both_fixed_scenarios(self):
        calls=[]
        sequence=iter(("get_preferences","get_current","finish",
                       "get_history","get_current","get_preferences","finish"))
        def transport(request,timeout):
            # Injected transport simulates API protocol only; count attempts.
            calls.append(json.loads(request.data))
            return reply(next(sequence))
        r=v.run_compatibility(credentials=(self.KEY,"gemini-fixture"),real_transport=transport)
        self.assertEqual(r["real_model_request_attempts"],7)
        self.assertEqual(r["fixture_model_requests"],0)
        self.assertTrue(r["all_model_compatibility_checks_passed"])
        self.assertEqual(len(calls),7)
        self.assertEqual([x["model_request_attempts"] for x in r["scenarios"]],[3,4])
        self.assertNotIn(self.KEY,json.dumps(r))
        self.assertNotIn("PRIVATE-",json.dumps(calls))

    def test_429_stops_second_scenario_no_retry_local_fallback(self):
        calls=[]
        def transport(request,timeout):
            calls.append(True)
            raise HTTPError(request.full_url,429,"PRIVATE-quota-body",{},None)
        r=v.run_compatibility(credentials=(self.KEY,"gemini-fixture"),real_transport=transport)
        self.assertEqual(calls,[True])
        self.assertEqual(r["real_model_request_attempts"],1)
        self.assertFalse(r["all_model_compatibility_checks_passed"])
        self.assertEqual(r["scenarios"][0]["model_status"],"quota_fallback")
        self.assertTrue(r["scenarios"][0]["local_fallback_usable"])
        self.assertTrue(r["scenarios"][0]["quota_reported"])
        self.assertEqual(r["scenarios"][1]["status"],"not_run_after_quota_or_unavailable")
        self.assertNotIn("PRIVATE-",json.dumps(r))

    def test_malformed_or_unavailable_does_not_retry_paid_calls(self):
        calls=[]
        def transport(request,timeout):
            calls.append(True)
            return Reply(b"PRIVATE-invalid-response")
        r=v.run_compatibility(credentials=(self.KEY,"gemini-fixture"),real_transport=transport)
        self.assertEqual(len(calls),1)
        self.assertEqual(r["scenarios"][0]["model_status"],"unavailable_fallback")
        self.assertTrue(r["scenarios"][0]["local_fallback_usable"])
        self.assertEqual(r["scenarios"][1]["status"],"not_run_after_quota_or_unavailable")
        self.assertNotIn("PRIVATE-",json.dumps(r))

    def test_invalid_early_finish_not_counted_as_success(self):
        calls=[]
        def transport(request,timeout):
            calls.append(True)
            return reply("finish")
        r=v.run_compatibility(credentials=(self.KEY,"gemini-fixture"),real_transport=transport)
        self.assertEqual(len(calls),2) # exactly one distinct scenario call each
        self.assertEqual(r["completed_model_scenarios"],0)
        self.assertEqual(r["usable_local_fallback_scenarios"],2)
        self.assertTrue(all(x["model_status"]=="invalid_fallback" for x in r["scenarios"]))

    def test_private_native_model_message_not_forwarded_to_next_transport(self):
        calls=[]
        def transport(request,timeout):
            calls.append(True)
            return reply("get_preferences",text=v._FIXTURE_NAME)
        r=v.run_compatibility(credentials=(self.KEY,"gemini-fixture"),real_transport=transport)
        self.assertEqual(len(calls),1)
        self.assertEqual(r["scenarios"][0]["blocked_requests"],1)
        self.assertFalse(r["scenarios"][0]["outbound_privacy_verified"])
        self.assertTrue(r["scenarios"][0]["local_fallback_usable"])
        self.assertNotIn(v._FIXTURE_NAME,json.dumps(r))

    def test_transport_hard_caps_and_wrong_endpoint_before_external_call(self):
        total=[0];calls=[]
        def transport(req,timeout):
            calls.append(True);return reply("finish")
        budget=v._BudgetedTransport("gemini-fixture",self.KEY,transport,("PRIVATE-fixture-name",),total)
        good=Request("https://generativelanguage.googleapis.com/v1beta/models/gemini-fixture:generateContent",
                     data=b'{"contents":[]}',method="POST")
        wrong=Request("https://invalid.example/test",data=b'{}',method="POST")
        with self.assertRaises(v.VerificationError):budget(wrong,15)
        for _ in range(4):budget(good,15)
        with self.assertRaises(v.VerificationError):budget(good,15)
        second=v._BudgetedTransport("gemini-fixture",self.KEY,transport,(),total)
        for _ in range(4):second(good,15)
        with self.assertRaises(v.VerificationError):second(good,15)
        third=v._BudgetedTransport("gemini-fixture",self.KEY,transport,(),total)
        with self.assertRaises(v.VerificationError):third(good,15)
        self.assertEqual(len(calls),8)
        self.assertEqual(total[0],8)

    def test_outbound_raw_key_and_identity_blocked_before_transport(self):
        def deny(*a,**kw):self.fail("Unauthorized payload sent")
        budget=v._BudgetedTransport("gemini-fixture",self.KEY,deny,("PRIVATE-forbidden",),[0])
        for body in ({"route_id":"public"}, {"text":"PRIVATE-forbidden"}, {"text":self.KEY}):
            req=Request("https://generativelanguage.googleapis.com/v1beta/models/gemini-fixture:generateContent",
                        data=json.dumps(body).encode(),method="POST")
            with self.assertRaises(v.VerificationError):budget(req,15)
        self.assertEqual(budget.attempted,0)
        self.assertEqual(budget.blocked,3)


class CliTests(unittest.TestCase):
    def command(self,argv):
        out=StringIO();err=StringIO()
        with redirect_stdout(out),redirect_stderr(err):
            try:code=v.main(argv)
            except SystemExit as exc:code=exc.code
        return code,out.getvalue(),err.getvalue()

    def test_offline_never_loads_credentials(self):
        with patch.object(v,"load_credentials",side_effect=AssertionError("Credential access in offline lane")):
            code,out,err=self.command([])
        self.assertEqual(code,0,err)
        r=json.loads(out)
        self.assertEqual(r["reused_controlled_evaluation"]["controlled_cases"],22)
        self.assertEqual(r["paired_compatibility"]["real_model_request_attempts"],0)

    def test_real_missing_config_explicit_not_tested_no_transport(self):
        with patch.object(v,"load_credentials",side_effect=v.VerificationError("PRIVATE-config-error")),patch.object(v,"run_compatibility",side_effect=AssertionError("No configuration")):
            code,out,err=self.command(["--real-model"])
        self.assertEqual(code,1)
        r=json.loads(out)["paired_compatibility"]
        self.assertEqual(r["configuration_status"],"not_configured_or_invalid")
        self.assertEqual(r["real_model_request_attempts"],0)
        self.assertTrue(all(x["status"]=="not_tested_no_valid_configuration" for x in r["scenarios"]))
        self.assertNotIn("PRIVATE-",out+err)

    def test_credential_file_and_archive_flags_require_explicit_scope(self):
        with patch.object(v,"load_credentials",side_effect=AssertionError("No credential access")):
            for argv in (["--env-file",".env"],["--archive-index-dir","x"],
                         ["--real-model","--archive-index-dir","x","--archive-walk-dir","y","--archive-shape-dir","z"]):
                code,_,_=self.command(argv)
                self.assertEqual(code,2)

    def test_output_existing_refused_before_real_model(self):
        with TemporaryDirectory() as tmp:
            dest=Path(tmp)/"report.json";dest.write_text("keep")
            with patch.object(v,"load_credentials",side_effect=AssertionError("No credential access")):
                code,out,err=self.command(["--real-model","--output",str(dest)])
            self.assertEqual(code,1)
            self.assertEqual(dest.read_text(),"keep")


if __name__=="__main__":unittest.main()
