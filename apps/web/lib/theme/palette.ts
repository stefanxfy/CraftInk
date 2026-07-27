/** 「墨·工」 palette — paper + ink + cinnabar (D-06 / visual style). */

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
  muiPrimary: { main: '#B6553A', dark: '#7E3A24', light: '#D2785A' } as const,
  muiSecondary: { main: '#5B8A72', dark: '#3D5F4E', light: '#82A893' } as const,
};

export const inkTheme = {
  token: {
    colorPrimary: inkPalette.cinnabar,
    colorInfo: inkPalette.cinnabar,
    colorSuccess: inkPalette.success,
    colorWarning: inkPalette.warning,
    colorError: inkPalette.error,
    colorBgBase: inkPalette.paper,
    colorTextBase: inkPalette.ink,
    fontFamily: 'PingFang SC, Inter, system-ui, sans-serif',
    borderRadius: 2,
    wireframe: false,
  },
  components: {
    Layout: {
      headerBg: inkPalette.paper,
      headerColor: inkPalette.ink,
      siderBg: inkPalette.paperSoft,
    },
    Card: {
      colorBgContainer: '#FFFFFF',
    },
    Button: {
      primaryShadow: 'none',
      defaultBorderColor: inkPalette.line,
    },
  },
};
