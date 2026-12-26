/**
 * Clean modern appearance configuration for Clerk React components.
 */
export const warmPaperClerkAppearance = {
  variables: {
    colorPrimary: "#0F172A",
    colorBackground: "#FFFFFF",
    colorInputBackground: "#FFFFFF",
    colorText: "#0F172A",
    colorTextSecondary: "#64748B",
    colorInputText: "#0F172A",
    colorDanger: "#B91C1C",
    colorSuccess: "#047857",
    colorNeutral: "#64748B",
    fontFamily: '"Inter", system-ui, -apple-system, sans-serif',
    fontFamilyButtons: '"Inter", system-ui, -apple-system, sans-serif',
    borderRadius: "10px",
  },
  elements: {
    card: {
      boxShadow: "0 1px 3px rgba(15, 23, 42, 0.06), 0 8px 24px rgba(15, 23, 42, 0.04)",
      border: "1px solid #E2E8F0",
      borderRadius: "16px",
      backgroundColor: "#FFFFFF",
    },
    formButtonPrimary: {
      backgroundColor: "#0F172A",
      color: "#FFFFFF",
      borderRadius: "10px",
      boxShadow: "none",
      fontWeight: 500,
    },
    formFieldInput: {
      border: "1px solid #E2E8F0",
      borderRadius: "10px",
      boxShadow: "none",
    },
    socialButtonsBlockButton: {
      border: "1px solid #E2E8F0",
      borderRadius: "10px",
      boxShadow: "none",
    },
    footerActionLink: {
      color: "#059669",
      textDecoration: "none",
      fontWeight: 500,
    },
  },
};
