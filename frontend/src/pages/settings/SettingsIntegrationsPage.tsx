import { PlexSettingsPanel } from "@/components/settings/PlexSettingsPanel";
import { YubalPanel } from "@/components/settings/YubalPanel";

/** Settings → Integrations: the Plex connection, and yubal, the downloader
 * Find music sends links to. slskd lives under Sources. */
export function SettingsIntegrationsPage() {
  return (
    <div className="flex flex-col gap-6">
      <PlexSettingsPanel />
      <YubalPanel />
    </div>
  );
}
