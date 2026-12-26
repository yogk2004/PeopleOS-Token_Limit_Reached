import { motion } from "motion/react";
import { useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router";
import { Logo, ThemeToggle } from "../components/AppShell";
import { Button } from "../components/Button";
import { Input } from "../components/Field";
import { useAuth } from "../lib/auth";
import { fadeUp, stagger } from "../lib/motion";

export function LoginPage() {
  const { login, error } = useAuth();
  const navigate = useNavigate();
  const location = useLocation() as { state?: { from?: string } };
  const [email, setEmail] = useState("kavya.iyer@tbo.example");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      await login(email, password);
      navigate(location.state?.from ?? "/", { replace: true });
    } catch {
      /* error is shown from auth state */
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid min-h-dvh lg:grid-cols-[1.1fr_1fr]">
      <section className="relative hidden overflow-hidden bg-lagoon-800 p-12 text-sand-50 lg:flex lg:flex-col lg:justify-between">
        <div className="absolute -right-32 -top-32 size-[520px] rounded-full bg-lagoon-600/50 blur-3xl" aria-hidden />
        <div className="absolute -bottom-40 left-10 size-[420px] rounded-full bg-saffron-500/25 blur-3xl" aria-hidden />
        <div className="relative"><Logo /></div>
        <motion.div variants={stagger(0.08)} initial="hidden" animate="show" className="relative max-w-lg">
          <motion.p variants={fadeUp} className="eyebrow text-lagoon-200">Agent-first HR, governed</motion.p>
          <motion.h1 variants={fadeUp} className="mt-3 text-4xl text-sand-0">Agents do the work. People make the decisions that matter.</motion.h1>
          <motion.p variants={fadeUp} className="mt-4 text-lagoon-100">
            Every action an agent takes, including reads, passes the policy decision point. Reserved decisions always wait for a named human. Personal identifiers never reach a model.
          </motion.p>
          <motion.dl variants={fadeUp} className="mt-8 grid grid-cols-3 gap-4 text-sm">
            <div><dt className="text-lagoon-200">Policy checks</dt><dd className="num text-xl text-sand-0">every action</dd></div>
            <div><dt className="text-lagoon-200">Auto-approvals</dt><dd className="num text-xl text-sand-0">zero</dd></div>
            <div><dt className="text-lagoon-200">Audit log</dt><dd className="num text-xl text-sand-0">hash-chained</dd></div>
          </motion.dl>
        </motion.div>
        <p className="relative text-xs text-lagoon-200">Synthetic demo data only. No real employee information is used anywhere in this build.</p>
      </section>
      <section className="flex flex-col p-6 lg:p-12">
        <div className="flex items-center justify-between lg:justify-end">
          <div className="lg:hidden"><Logo /></div>
          <ThemeToggle />
        </div>
        <motion.form variants={fadeUp} initial="hidden" animate="show" onSubmit={(e) => void submit(e)} className="m-auto flex w-full max-w-sm flex-col gap-5">
          <div>
            <h2>Sign in</h2>
            <p className="mt-1 text-sm text-ink-2">Demo accounts use the password set as <code>DEMO_PASSWORD</code> in your <code>.env</code>. It is never shown here.</p>
          </div>
          <Input label="Work email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required />
          <Input label="Password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
          {error && <p role="alert" className="rounded-md bg-danger-500/10 px-3 py-2 text-sm text-danger-700 dark:text-danger-500">{error}</p>}
          <Button type="submit" size="lg" loading={busy}>Continue</Button>
          <p className="text-xs text-ink-3">Slack and Teams users: sign in here once, open Chat, choose “Link Slack” or “Link Teams” and type the six-digit code to the bot. The same account and the same policies apply there.</p>
        </motion.form>
      </section>
    </div>
  );
}
