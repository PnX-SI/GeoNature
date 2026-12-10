export interface Provider {
  id_provider: string;
  is_external: boolean;
  label: string;
  login_url: string;
  logout_url: string;
  logo: string;
  is_secondary: boolean;
  is_hidden: boolean;
}
