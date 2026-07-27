import type { ThemeConfig } from 'antd';

/** 「墨·工」 palette (paper + ink + cinnabar) shared with CSS variables. */
export const inkPalette = {
  paper: '#F7F5F0',
  paperSoft: '#EFE9DE',
  ink: '#1F1B16',
  inkSoft: '#4F463C',
  inkMuted: '#8A8275',
  cinnabar: '#B6553A',
  cinnabarSoft: '#D2785A',
  jade: '#5B8A72',
  line: '#D9D2C2',
  error: '#B5372C',
  warning: '#C28F2C',
  success: '#5B8A72',
};

export const inkTheme: ThemeConfig = {
  token: {
    colorPrimary: inkPalette.cinnabar,
    colorInfo: inkPalette.cinnabar,
    colorSuccess: inkPalette.success,
    colorWarning: inkPalette.warning,
    colorError: inkPalette.error,
    colorBgBase: inkPalette.paper,
    colorTextBase: inkPalette.ink,
    fontFamily:
      "PingFang SC, 'Hiragino Sans GB', 'Microsoft YaHei', Inter, system-ui, sans-serif",
    borderRadius: 2,
    wireframe: false,
  },
  components: {
    Layout: {
      headerBg: inkPalette.paper,
      headerColor: inkPalette.ink,
      siderBg: inkPalette.paperSoft,
      bodyBg: inkPalette.paper,
    },
    Card: {
      colorBgContainer: '#FFFFFF',
    },
    Button: {
      primaryShadow: 'none',
      defaultBorderColor: inkPalette.line,
    },
    Menu: {
      itemSelectedBg: 'rgba(182, 85, 58, 0.12)',
      itemSelectedColor: inkPalette.cinnabar,
      itemHoverBg: 'rgba(182, 85, 58, 0.06)',
    },
  },
};
