import { useEffect, useState } from "react";

import {
  type YubalSettings,
  useSaveYubalSettings,
  useTestYubal,
  useYubalSettings,
} from "@/api/useYubal";
import { Spinner, Success } from "@/components/icons";
import { ErrorState } from "@/components/system/ErrorState";
import { SettingsSection } from "@/components/system/SettingsSection";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

/** Settings → Sources → yubal: the address of the yubal that Find music
 * sends links to, and a connection test. The Plex and slskd panels' shape:
 * Save persists, Test checks the SAVED address and answers in one line —
 * connected, or the server's own reason. yubal has no key, so there is no
 * secret field. */
export function YubalPanel() {
  const settings = useYubalSettings();

  if (settings.isPending) {
    return (
      <Panel>
        <output className="text-muted-foreground block text-sm">
          Loading yubal settings…
        </output>
      </Panel>
    );
  }
  if (settings.isError) {
    return (
      <Panel>
        <ErrorState
          variant="inline"
          message="Couldn’t load yubal settings."
          onRetry={() => void settings.refetch()}
        />
      </Panel>
    );
  }
  return (
    <Panel>
      <YubalSettingsEditor initial={settings.data} />
    </Panel>
  );
}

function YubalSettingsEditor({ initial }: Readonly<{ initial: YubalSettings }>) {
  const save = useSaveYubalSettings();
  const test = useTestYubal();
  const [baseUrl, setBaseUrl] = useState(initial.base_url);
  // One always-mounted polite live region for save/test success, as in the
  // Plex and slskd panels: a region must exist before its text changes to be
  // announced reliably.
  const [statusMsg, setStatusMsg] = useState("");

  // Reseed when the saved value changes (after a Save's refetch) without a
  // remount, which would strand keyboard focus on <body>.
  useEffect(() => {
    setBaseUrl(initial.base_url);
  }, [initial.base_url]);

  // Test probes the SAVED address, so testing an edited one would test the old
  // value: Test waits for a Save.
  const dirty = baseUrl !== initial.base_url;

  function handleSave() {
    // Pending is `aria-disabled`, not `disabled` (see the buttons), so a
    // second press reaches here and must do nothing.
    if (save.isPending) return;
    setStatusMsg("");
    test.reset();
    save.mutate(baseUrl, {
      onSuccess: (saved) => {
        // The server saves the address stripped, so this PUT can answer with
        // exactly what was already saved (the saved address plus a typed
        // trailing space). Nothing else moves the field back: the reseed
        // effect only runs when the SAVED value changes, so without taking
        // the reply here the field would keep the space, stay dirty, and
        // Test connection would stay disabled forever.
        setBaseUrl(saved.base_url);
        setStatusMsg("yubal settings saved.");
      },
    });
  }

  function handleTest() {
    if (test.isPending) return;
    setStatusMsg("");
    save.reset();
    test.mutate(undefined, {
      onSuccess: (connection) => {
        if (connection.ok) setStatusMsg("Connected to yubal.");
      },
    });
  }

  const result = test.data;

  return (
    <>
      <div className="flex flex-col gap-1">
        <label htmlFor="yubal-base-url" className="text-sm font-medium">
          Base URL
        </label>
        <Input
          id="yubal-base-url"
          placeholder="http://127.0.0.1:8000"
          value={baseUrl}
          onChange={(e) => setBaseUrl(e.target.value)}
          className="max-w-md font-mono"
        />
      </div>

      <div className="border-border flex flex-wrap items-center gap-3 border-t pt-4">
        {/* Pending is the button's own press: `aria-disabled`, so keyboard
            focus stays on it (`disabled` drops it to <body>). Test is
            `disabled` only while it is not allowed yet, the form being dirty. */}
        <Button
          onClick={handleSave}
          aria-disabled={save.isPending}
          className="aria-disabled:opacity-50"
        >
          {save.isPending ? (
            <>
              <Spinner className="size-4 animate-spin" aria-hidden="true" />
              Saving…
            </>
          ) : (
            "Save"
          )}
        </Button>
        <Button
          variant="outline"
          onClick={handleTest}
          disabled={dirty}
          aria-disabled={test.isPending}
          className="aria-disabled:opacity-50"
        >
          {test.isPending ? (
            <>
              <Spinner className="size-4 animate-spin" aria-hidden="true" />
              Testing…
            </>
          ) : (
            "Test connection"
          )}
        </Button>

        {dirty && (
          <p className="text-muted-foreground text-xs">
            Save before testing. Test uses your saved settings.
          </p>
        )}

        <p
          role="status"
          aria-live="polite"
          className={statusMsg ? "text-success flex items-center gap-1 text-sm" : "sr-only"}
        >
          {statusMsg ? (
            <>
              <Success className="size-4" aria-hidden="true" />
              {statusMsg}
            </>
          ) : null}
        </p>

        {save.isError && (
          <p className="text-destructive text-sm" role="alert">
            Couldn’t save yubal settings. Try again.
          </p>
        )}
        {result && !result.ok && (
          <p className="text-destructive text-sm" role="alert">
            {result.error ?? "Couldn’t reach yubal."}
          </p>
        )}
        {test.isError && (
          <p className="text-destructive text-sm" role="alert">
            Connection test failed. Check the URL.
          </p>
        )}
      </div>
    </>
  );
}

function Panel({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <SettingsSection
      title="yubal"
      description="Connect yubal, the YouTube Music downloader. Find music sends it what you add."
    >
      {children}
    </SettingsSection>
  );
}
