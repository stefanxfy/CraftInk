import type { ReactNode } from 'react';

import { ConfirmDestructiveModal } from '../../components/feedback/ConfirmDestructiveModal';
import { AppShell } from '../../components/shell/AppShell';

export default function WorkspaceLayout({ children }: { children: ReactNode }) {
  return (
    <AppShell>
      {children}
      <ConfirmDestructiveModal />
    </AppShell>
  );
}
