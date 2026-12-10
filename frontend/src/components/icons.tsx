/** Minimal inline icon set — no icon library dependency. */

interface IconProps {
  size?: number;
  className?: string;
}

function base(size: number, className?: string) {
  return {
    width: size,
    height: size,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.9,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    className,
    "aria-hidden": true,
  };
}

export const IconDashboard = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <rect x="3" y="3" width="7" height="9" rx="1.5" />
    <rect x="14" y="3" width="7" height="5" rx="1.5" />
    <rect x="14" y="12" width="7" height="9" rx="1.5" />
    <rect x="3" y="16" width="7" height="5" rx="1.5" />
  </svg>
);

export const IconUsers = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <circle cx="9" cy="8" r="3.4" />
    <path d="M2.5 20a6.5 6.5 0 0 1 13 0" />
    <path d="M17 5.2a3.2 3.2 0 0 1 0 5.9" />
    <path d="M18.4 14.2A5.6 5.6 0 0 1 21.5 19" />
  </svg>
);

export const IconBriefcase = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <rect x="2.5" y="7" width="19" height="13" rx="2" />
    <path d="M8.5 7V5.2A1.7 1.7 0 0 1 10.2 3.5h3.6A1.7 1.7 0 0 1 15.5 5.2V7" />
    <path d="M2.5 12.5h19" />
  </svg>
);

export const IconPipeline = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="M4 5h6l2 4H4z" />
    <path d="M4 15h10l2 4H4z" />
    <path d="M14 9h6" />
    <path d="M12 5h8" />
  </svg>
);

export const IconPhone = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="M6.2 3.5h3l1.6 4-2 1.4a12 12 0 0 0 6.3 6.3l1.4-2 4 1.6v3a2 2 0 0 1-2.2 2A16.5 16.5 0 0 1 4.2 5.7a2 2 0 0 1 2-2.2z" />
  </svg>
);

export const IconUpload = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="M12 16V4" />
    <path d="M7.5 8.5 12 4l4.5 4.5" />
    <path d="M4 15v3.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V15" />
  </svg>
);

export const IconDownload = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="M12 4v12" />
    <path d="M7.5 11.5 12 16l4.5-4.5" />
    <path d="M4 15v3.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V15" />
  </svg>
);

export const IconHistory = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <circle cx="12" cy="12" r="8.5" />
    <path d="M12 7.5V12l3 1.8" />
  </svg>
);

export const IconPlus = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="M12 5v14" />
    <path d="M5 12h14" />
  </svg>
);

export const IconCheck = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="m4.5 12.5 5 5 10-11" />
  </svg>
);

export const IconX = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="M6 6l12 12" />
    <path d="M18 6 6 18" />
  </svg>
);

export const IconAlert = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="M12 3.5 21.5 20H2.5z" />
    <path d="M12 9.5v4" />
    <circle cx="12" cy="16.6" r="0.9" fill="currentColor" stroke="none" />
  </svg>
);

export const IconSearch = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <circle cx="10.5" cy="10.5" r="6.5" />
    <path d="m15.5 15.5 4.5 4.5" />
  </svg>
);

export const IconArrowLeft = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="M19 12H5" />
    <path d="m11 6-6 6 6 6" />
  </svg>
);

export const IconShield = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="M12 3 4.5 6v5.5c0 4.4 3 8.1 7.5 9.5 4.5-1.4 7.5-5.1 7.5-9.5V6z" />
    <path d="m9 12 2 2 4-4.2" />
  </svg>
);

export const IconFile = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="M14 3.5H7a1.5 1.5 0 0 0-1.5 1.5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8z" />
    <path d="M14 3.5V8h4.5" />
  </svg>
);

export const IconPanelLeft = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <rect x="3" y="4" width="18" height="16" rx="2" />
    <path d="M9 4v16" />
  </svg>
);

export const IconArrowRight = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <path d="M5 12h14" />
    <path d="m13 6 6 6-6 6" />
  </svg>
);

export const IconInfo = ({ size = 17, className }: IconProps) => (
  <svg {...base(size, className)}>
    <circle cx="12" cy="12" r="8.5" />
    <path d="M12 11v5" />
    <circle cx="12" cy="8" r="0.9" fill="currentColor" stroke="none" />
  </svg>
);
