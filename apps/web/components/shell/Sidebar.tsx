'use client';

import { Menu } from 'antd';
import type { MenuProps } from 'antd';
import { usePathname, useRouter } from 'next/navigation';

import { useUiStore } from '../../stores';

type Module = 'tasks' | 'styles' | 'knowledge' | 'settings';

export function Sidebar() {
  const pathname = usePathname() ?? '/';
  const router = useRouter();
  const setActive = useUiStore((s) => s.setActiveModule);

  const root = pathname.split('/')[1] as Module | '';
  const activeKey = (root in
    {
      tasks: true,
      styles: true,
      knowledge: true,
      settings: true,
    }
    ? root
    : 'tasks') as Module;
  setActive(activeKey);

  const items: MenuProps['items'] = [
    { key: 'tasks', label: '任务 · Tasks', icon: <span>📜</span> },
    { key: 'styles', label: '写作风格 · Styles', icon: <span>🎨</span> },
    { key: 'knowledge', label: '知识库 · Knowledge', icon: <span>📚</span> },
    { key: 'settings', label: '设置 · Settings', icon: <span>⚙️</span> },
  ];

  return (
    <Menu
      mode="inline"
      selectedKeys={[activeKey]}
      items={items}
      style={{ height: '100%', background: 'transparent', borderRight: 0 }}
      onClick={(info) => {
        router.push(`/${info.key}`);
      }}
    />
  );
}
